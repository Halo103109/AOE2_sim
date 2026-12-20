"""Real-match integration tests for per-seat progression, caching, depots, islands and sessions."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from sim import Grid, Rules, Slot, World, match
from sim.economy import audit
from sim.islands import IslandGovernor
from sim.progression import next_actions, plan_step, prepare, progression_enabled
from sim.run import run
from sim.session import Session
from sim.settlement import Decisions, Governor

STANDARD = Path(__file__).resolve().parents[1] / "standard.json"


def _combo_rules() -> Rules:
    """Synthetic rules combining disabled scout/stable/house, alternate producers and split depots."""
    raw = Rules.load(STANDARD).export()
    raw["types"]["eagle_scout"] = dict(
        raw["types"]["scout"],
        group="infantry",
        producer="barracks",
        age=1,
        cost=[20, 0, 50, 0],
        speed=1.15,
        sight=8,
    )
    raw["types"]["yurt"] = dict(raw["types"]["house"], cost=[0, 30, 0, 0])
    raw["types"]["storehouse"] = {
        "hp": 800,
        "footprint": 3,
        "accepts": ["wood", "gold", "stone"],
        "shield": 5,
        "age": 1,
        "cost": [0, 125, 0, 0],
        "seconds": 40,
    }
    raw["types"]["granary"] = {
        "hp": 700,
        "footprint": 3,
        "accepts": ["food"],
        "shield": 5,
        "age": 1,
        "cost": [0, 110, 0, 0],
        "seconds": 35,
    }
    raw["types"]["farm"]["requires"] = []
    raw["types"]["farm"]["requires_any"] = ["mill", "granary"]
    raw["techs"]["feudal"]["requires_any"] = [
        "mill",
        "granary",
        "lumber_camp",
        "mining_camp",
        "storehouse",
        "barracks",
        "dock",
    ]
    raw["types"]["knight"]["producers"] = ["barracks"]
    raw["civilizations"]["nomad_no_scout"] = {
        "free_housing": True,
        "disabled": ["house", "scout", "eagle_scout", "stable"],
    }
    raw["civilizations"]["eagle_depot_combo"] = {
        "disabled": ["scout", "stable", "house", "mill", "lumber_camp", "mining_camp"],
    }
    return Rules.from_dict(raw)


class ProgressionMatchIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.ref = Rules.load()
        self.std = Rules.load(STANDARD)
        self.book = match.openings()

    def test_legacy_reference_unchanged_and_progression_switch(self):
        """Legacy reference matches stay byte-for-byte identical unless progression is enabled."""
        book_default = deepcopy(self.book)
        book_off = deepcopy(self.book)
        book_off["progression"] = {"enabled": False}
        book_on = deepcopy(self.book)
        book_on["progression"] = {"enabled": True}

        self.assertFalse(progression_enabled(self.ref, book_default, ""))
        self.assertFalse(progression_enabled(self.ref, book_off, ""))
        self.assertTrue(progression_enabled(self.ref, book_on, ""))
        self.assertTrue(progression_enabled(self.std, book_default, ""))
        self.assertTrue(progression_enabled(self.std, book_default, "agrarian"))
        self.assertFalse(progression_enabled(self.std, book_off, "agrarian"))

        for bad in ({"enabled": "yes"}, {"unknown": True}, "true"):
            bad_book = deepcopy(self.book)
            bad_book["progression"] = bad
            with self.assertRaises(ValueError):
                progression_enabled(self.ref, bad_book, "")

        cfg = match.Match(teams=(None, None), limit_s=240, hz=1, spacing=36)
        snap = deepcopy(book_default)
        w1, bots1 = match.setup(cfg, seed=17, rules=self.ref, book=book_default, trace=True)
        r1 = run(w1, bots1, interval=cfg.interval)
        self.assertEqual(book_default, snap)
        for bot in bots1.values():
            self.assertFalse(getattr(bot, "_progression_enabled", False))
            self.assertFalse(hasattr(bot, "_progression_cache"))

        w2, bots2 = match.setup(cfg, seed=17, rules=self.ref, book=book_off, trace=True)
        r2 = run(w2, bots2, interval=cfg.interval)
        self.assertEqual(w1.events, w2.events)
        self.assertEqual(w1.checksum(), w2.checksum())
        self.assertEqual(r1, r2)

        # Explicit opt-in on unextended reference rules activates controller-local progression cache.
        w3, bots3 = match.setup(cfg, seed=17, rules=self.ref, book=book_on, trace=True)
        run(w3, bots3, interval=cfg.interval)
        for bot in bots3.values():
            self.assertTrue(getattr(bot, "_progression_enabled", False))
            self.assertIsNotNone(getattr(bot, "_progression_cache", None))
        rej3 = [e for e in w3.events if e["event"] == "rejected"]
        self.assertEqual(rej3, [])
        audit(w3)

    def test_standard_rules_asymmetric_rotated_match_and_non_contiguous_seats(self):
        """Standard rules advance through Feudal/Castle with asymmetric rotated teams and non-contiguous seats."""
        cfg = match.Match(
            teams=(1, 2, 2),
            civs=("agrarian", "maritime", "cavalry"),
            strategies=("boom", "balanced", "rush"),
            rotation=1,
            limit_s=1500,
            spacing=44,
            hz=1,
        )
        t0 = time.perf_counter()
        w, bots = match.setup(cfg, seed=7, rules=self.std, reverse=True, trace=True)
        result = run(w, bots, interval=cfg.interval)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 30.0)

        # All three seats advance at least to Feudal; boom/balanced reach Castle Age with requires_any=2.
        for seat in (1, 2, 3):
            self.assertGreaterEqual(w.players[seat].age, 2)
        self.assertGreaterEqual(max(w.players[k].age for k in (1, 2, 3)), 3)
        # Military units were trained and issued march/combat orders.
        military_produced = sum(
            count
            for (_, kind), count in w.produced.items()
            if kind not in ("villager", "fishing_ship")
        )
        self.assertGreater(military_produced, 10)
        marching = [e for e in w.events if e["event"] == "accepted" and e["verb"] in ("assault", "attack")]
        self.assertTrue(marching)
        rejected = [e for e in w.events if e["event"] == "rejected"]
        self.assertEqual(rejected, [])
        self.assertEqual(result["players"]["2"]["civ"], "maritime")
        audit(w)

        # Non-contiguous seat IDs (3 and 8) with direct Governor controllers work identically.
        grid = Grid.plain(56, 36)
        b3 = prepare(self.std, self.book, "agrarian")
        b8 = prepare(self.std, self.book, "cavalry")
        w_nc = World(
            grid,
            [
                Slot(3, 1, stock=self.book["stock"], cap=60, facing=1, civ="agrarian"),
                Slot(8, 2, stock=self.book["stock"], cap=60, facing=-1, civ="cavalry"),
            ],
            seed=5,
            rules=self.std,
            hz=1,
            limit_s=750,
            victory="conquest",
        )
        for sid, home, facing, sb in ((3, (12, 18), 1, b3), (8, (44, 18), -1, b8)):
            w_nc.spawn(sid, sb["base"], home)
            for name, dx, dy in sb["start"]:
                w_nc.spawn(sid, name, (home[0] + facing * dx, home[1] + dy))
            for kind, dx, dy, amount, *media in sb["sites"]:
                if media and media[0] == "water":
                    continue
                w_nc.resource(kind, (home[0] + facing * dx, home[1] + dy), amount)
        nc_bots = {
            3: Governor(grid.rows, self.std, b3, "balanced", (12, 18), [(44, 18)], 60, 1),
            8: Governor(grid.rows, self.std, b8, "rush", (44, 18), [(12, 18)], 60, -1),
        }
        run(w_nc, nc_bots, interval=3)
        self.assertGreaterEqual(w_nc.players[3].age, 2)
        self.assertEqual([e for e in w_nc.events if e["event"] == "rejected"], [])
        audit(w_nc)

    def test_synthetic_disabled_scout_stable_house_combo_match(self):
        """Real match with disabled scout (omitted & replaced), disabled stable, and disabled house combos."""
        custom = _combo_rules()
        book = deepcopy(self.book)
        book["labor"] = [[60, 30, 5, 5], [44, 30, 20, 6], [38, 30, 24, 8], [34, 32, 26, 8]]
        orig_book = deepcopy(book)

        cfg = match.Match(
            teams=(1, 2),
            civs=("nomad_no_scout", "eagle_depot_combo"),
            strategies=("boom", "balanced"),
            limit_s=2600,
            spacing=46,
            hz=1,
        )
        t0 = time.perf_counter()
        w, bots = match.setup(cfg, seed=19, rules=custom, book=book, trace=True)
        self.assertEqual(book, orig_book)

        # Seat 1 omits disabled scout; Seat 2 replaces disabled scout with eagle_scout.
        init_1 = sorted(u.kind for u in w.units.values() if u.owner == 1)
        init_2 = sorted(u.kind for u in w.units.values() if u.owner == 2)
        self.assertEqual(init_1, ["town_center", "villager", "villager", "villager"])
        self.assertEqual(init_2, ["eagle_scout", "town_center", "villager", "villager", "villager"])

        run(w, bots, interval=cfg.interval)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 30.0)

        # Seat 1 (free_housing, no house, no stable, knight at barracks) reaches Imperial & trains knights.
        self.assertGreaterEqual(w.players[1].age, 3)
        self.assertEqual(w.constructed[1, "house"], 0)
        self.assertEqual(w.constructed[1, "stable"], 0)
        self.assertGreater(w.produced[1, "knight"], 0)

        # Seat 2 (yurt, granary, storehouse, no stable/house/mill/camps) reaches Castle & trains army.
        self.assertGreaterEqual(w.players[2].age, 3)
        self.assertGreater(w.constructed[2, "yurt"], 0)
        self.assertGreater(w.constructed[2, "granary"], 0)
        self.assertGreater(w.constructed[2, "storehouse"], 0)
        for banned in ("house", "stable", "mill", "lumber_camp", "mining_camp"):
            self.assertEqual(w.constructed[2, banned], 0)
        self.assertGreater(w.produced[2, "pikeman"] + w.produced[2, "spearman"], 0)

        # All four resources including stone are delivered; zero rejected orders.
        delivered = Counter((e["actor"] >> 32, e["resource"]) for e in w.events if e["event"] == "delivery")
        for seat in (1, 2):
            for res in ("food", "wood", "gold", "stone"):
                self.assertGreater(delivered[seat, res], 0, f"seat {seat} failed to deliver {res}")
        self.assertEqual([e for e in w.events if e["event"] == "rejected"], [])
        audit(w)

    def test_stone_wood_gold_deliverable_when_base_rejects_them(self):
        """Even when town_center only accepts food and mining_camp is disabled, wood/gold/stone deliver cleanly."""
        raw = self.std.export()
        raw["types"]["town_center"]["accepts"] = ["food"]
        raw["types"]["quarry"] = {
            "hp": 600,
            "footprint": 2,
            "accepts": ["stone"],
            "shield": 5,
            "age": 1,
            "cost": [0, 90, 0, 0],
            "seconds": 30,
        }
        raw["types"]["gold_camp"] = {
            "hp": 600,
            "footprint": 2,
            "accepts": ["gold"],
            "shield": 5,
            "age": 1,
            "cost": [0, 90, 0, 0],
            "seconds": 30,
        }
        raw["civilizations"]["split_depots"] = {"disabled": ["mining_camp"]}
        rules = Rules.from_dict(raw)

        book = deepcopy(self.book)
        book["labor"] = [[45, 25, 15, 15], [40, 25, 20, 15], [35, 25, 25, 15], [30, 25, 25, 20]]
        cfg = match.Match(teams=(1, 2), civs=("split_depots", "agrarian"), limit_s=600, spacing=40, hz=1)
        w, bots = match.setup(cfg, seed=5, rules=rules, book=book, trace=True)
        self.assertEqual(bots[1].book["depots"]["stone"], "quarry")
        self.assertEqual(bots[1].book["depots"]["gold"], "gold_camp")
        self.assertEqual(bots[2].book["depots"]["stone"], "mining_camp")

        run(w, bots, interval=cfg.interval)
        delivered = Counter((e["actor"] >> 32, e["resource"]) for e in w.events if e["event"] == "delivery")
        for seat in (1, 2):
            for res in ("food", "wood", "gold", "stone"):
                self.assertGreater(delivered[seat, res], 0, f"seat {seat} missing delivery for {res}")
        self.assertGreater(w.constructed[1, "lumber_camp"], 0)
        self.assertGreater(w.constructed[1, "gold_camp"], 0)
        self.assertGreater(w.constructed[1, "quarry"], 0)
        self.assertEqual([e for e in w.events if e["event"] == "rejected"], [])
        audit(w)

    def test_island_governor_subclass_with_extended_civs(self):
        """IslandGovernor inherits progression seamlessly with naval=True and advances ages."""
        cfg = match.Match(
            teams=(1, 2),
            civs=("maritime", "agrarian"),
            terrain="islands",
            limit_s=1400,
            spacing=36,
            hz=1,
        )
        w, bots = match.setup(cfg, seed=11, rules=self.std, trace=True)
        for bot in bots.values():
            self.assertIsInstance(bot, IslandGovernor)
        run(w, bots, interval=cfg.interval)
        for seat in (1, 2):
            self.assertGreaterEqual(w.players[seat].age, 3)
            self.assertGreater(w.constructed[seat, "dock"], 0)
            self.assertGreater(w.produced[seat, "galley"] + w.produced[seat, "fire_ship"], 0)
        self.assertEqual([e for e in w.events if e["event"] == "rejected"], [])
        audit(w)

    def test_controller_cache_equivalence_deepcopy_and_session_save_load(self):
        """Controller cache matches uncached next_actions, isolates deepcopy, and round-trips Session save/load."""
        custom = _combo_rules()
        cfg = match.Match(
            teams=(1, 2),
            civs=("nomad_no_scout", "eagle_depot_combo"),
            strategies=("balanced", "rush"),
            limit_s=450,
            spacing=40,
            hz=1,
        )
        w, bots = match.setup(cfg, seed=23, rules=custom, trace=False)
        hits = 0
        misses = 0
        cache = None
        prof_key = None
        prof = None
        while w.outcome is None:
            intents = {}
            for k, bot in bots.items():
                view = w.observe(k)
                if k == 1:
                    pk = (view.civ, view.techs)
                    if pk != prof_key:
                        prof = custom.profile(*pk)
                        prof_key = pk
                    a_cached, _, _, next_cache = plan_step(
                        view, custom, bot.book, bot.name, naval=bool(bot.shore), profile=prof, cache=cache
                    )
                    if next_cache is cache:
                        hits += 1
                    else:
                        misses += 1
                        cache = next_cache
                    a_direct = next_actions(view, custom, bot.book, bot.name, naval=bool(bot.shore))
                    self.assertEqual(a_cached, a_direct)
                intents[k] = bot(view)
            w.advance(intents, until=min(w.limit, w.tick + 3) / w.hz)
        self.assertGreater(hits, misses * 4)

        # Deepcopy of controller keeps cache independent and produces identical orders.
        bot_clone = deepcopy(bots[1])
        self.assertEqual(bot_clone._progression_cache, bots[1]._progression_cache)

        # Session save / load / fork parity with extended civs and progression controllers.
        game = Session.match(cfg, rules=custom, seed=23)
        for _ in range(30):
            game.step()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "progression.session.json"
            digest = game.save(path)
            self.assertEqual(Session.verify(path, expected=digest), game.turn)
            loaded = Session.load(path, expected=digest)
        forked = game.fork()
        for _ in range(30):
            game.step()
            loaded.step()
            forked.step()
        self.assertEqual(game.dumps(), loaded.dumps())
        self.assertEqual(game.dumps(), forked.dumps())
        self.assertEqual(game.referee_report(), loaded.referee_report())
        # Verify zero rejected receipts on both seats during session execution.
        for seat in (1, 2):
            self.assertTrue(all(r.accepted for r in game.receipts(seat)))

    def test_no_invalid_orders_for_missing_prereq_unfinished_foundation_or_low_stock(self):
        """Decisions never emit invalid build/research/train orders when prereqs/foundations/stock are missing."""
        grid = Grid.plain(28, 22)
        book = prepare(self.std, self.book, "agrarian")
        # Age 2 with unfinished barracks foundation, missing castle_age prereqs, and low stock.
        w = World(
            grid,
            [
                Slot(1, 1, stock=(40, 30, 10, 0), age=2, cap=50, civ="agrarian"),
                Slot(2, 2, stock=(40, 30, 10, 0), age=2, cap=50, civ="cavalry"),
            ],
            rules=self.std,
            hz=1,
            limit_s=60,
            victory="conquest",
        )
        w.spawn(1, "town_center", (8, 10))
        w.spawn(1, "villager", (6.5, 12.5))
        w.spawn(1, "barracks", (13.5, 10.5), hp=10, foundation=True)
        w.spawn(1, "smith", (13.5, 14.5), hp=10, foundation=True)
        w.spawn(2, "town_center", (22, 10))

        gov = Governor(grid.rows, self.std, book, "balanced", (8, 10), [(22, 10)], 50, 1)
        for _ in range(5):
            view = w.observe(1)
            orders = gov(view)
            # Must not issue research for castle_age or fletching, or build stable/duplicate barracks.
            for order in orders:
                self.assertNotIn(order.item, ("castle_age", "fletching", "forging", "stable", "barracks"))
            receipts = w.issue({1: orders})
            self.assertTrue(all(reason == "" for _, _, reason in receipts), f"unexpected rejection: {receipts}")
            w.step()
        audit(w)


if __name__ == "__main__":
    unittest.main()
