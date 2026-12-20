"""Army production keeps training the base unit of an upgrade line while the upgrade is unaffordable."""
from __future__ import annotations

from pathlib import Path
import unittest

from sim import Grid, Rules, Slot, World
from sim.match import openings
from sim.run import run
from sim.settlement import Decisions, Governor

STANDARD = Path(__file__).resolve().parents[1] / "standard.json"
SPEARMAN = (35, 25, 0, 0)


def scene(stock, *, techs=(), civ="", progression=None, army=("pikeman",), rules=None):
    """Castle Age seat with an idle barracks, no workers and a single-line army plan."""
    rules = rules or Rules.load(STANDARD)
    if civ:
        raw = rules.export()
        raw["civilizations"][civ] = {"disabled": ["spearman"]}
        rules = Rules.from_dict(raw)
    book = openings()
    book["upgrades"] = []
    if progression is not None:
        book["progression"] = {"enabled": progression}
    plan = book["plans"]["balanced"]
    plan["workers"] = [0, 0, 0, 0]
    plan["army"] = [list(army)] * 4
    plan["force"] = [0, 5, 5, 5]
    grid = Grid.plain(48, 32)
    w = World(grid, [Slot(1, stock=stock, age=3, cap=20, techs=techs, civ=civ), Slot(2)],
              rules=rules, hz=1, trace=True, limit_s=120)
    home = (12, 16)
    w.spawn(1, "town_center", home)
    w.spawn(1, "barracks", (17.5, 12.5))
    w.spawn(2, "town_center", (38, 16))
    return w, Governor(grid.rows, rules, book, "balanced", home, [(38, 16)], 20, 1)


def trained(orders):
    return [o.item for o in orders if o.verb == "train"]


class ProductionRecoveryTests(unittest.TestCase):
    def test_unresearched_upgrade_trains_base_unit_at_real_price(self):
        w, bot = scene((100, 100, 0, 0))
        v = w.observe(1)
        decision = Decisions(bot, v)
        self.assertTrue(decision.use_progression)
        self.assertNotIn("pikes", v.techs)
        self.assertEqual(trained(bot(v)), ["spearman"])
        before = list(w.players[1].stock)
        w.advance({1: tuple(bot(w.observe(1)))}, until=1)
        spent = [b - a for b, a in zip(before, w.players[1].stock)]
        self.assertEqual(tuple(spent), SPEARMAN)
        self.assertEqual([e["cost"] for e in w.events if e["event"] == "queued"], [SPEARMAN])
        self.assertEqual([e for e in w.events if e["event"] == "rejected"], [])

    def test_no_base_unit_when_its_real_price_is_unaffordable(self):
        for stock in ((34, 100, 0, 0), (100, 24, 0, 0), (0, 0, 0, 0)):
            with self.subTest(stock=stock):
                w, bot = scene(stock)
                self.assertEqual(trained(bot(w.observe(1))), [])

    def test_existing_base_units_count_towards_the_upgraded_line(self):
        # Both units can be trained, but there is not enough for the upgrade.
        for spears, expected in ((0, "spearman"), (1, "knight"), (2, "knight")):
            with self.subTest(spears=spears):
                w, bot = scene((115, 100, 80, 0), army=("pikeman", "knight"))
                w.spawn(1, "stable", (17.5, 19.5))
                for i in range(spears):
                    w.spawn(1, "spearman", (7.5, 5.5 + i))
                self.assertEqual(trained(bot(w.observe(1))), [expected])

    def test_researched_upgrade_trains_upgraded_unit(self):
        w, bot = scene((100, 100, 0, 0), techs=("pikes",))
        self.assertEqual(trained(bot(w.observe(1))), ["pikeman"])

    def test_disabled_base_unit_is_not_substituted(self):
        w, bot = scene((100, 100, 0, 0), civ="no_spear")
        self.assertEqual(trained(bot(w.observe(1))), [])

    def test_legacy_controller_is_unchanged(self):
        w, bot = scene((100, 100, 0, 0), progression=False, rules=Rules.load())
        v = w.observe(1)
        self.assertFalse(Decisions(bot, v).use_progression)
        self.assertEqual(trained(bot(v)), [])

    def test_match_spends_only_observed_stock(self):
        w, bot = scene((200, 200, 0, 0))
        run(w, {1: bot}, interval=3)
        self.assertGreater(w.produced[1, "spearman"], 0)
        self.assertEqual(w.produced[1, "pikeman"], 0)
        spent = [s - e for s, e in zip((200, 200, 0, 0), w.players[1].stock)]
        self.assertEqual(spent, [n * w.produced[1, "spearman"] for n in SPEARMAN])
        self.assertEqual([e for e in w.events if e["event"] == "rejected"], [])


if __name__ == "__main__":
    unittest.main()
