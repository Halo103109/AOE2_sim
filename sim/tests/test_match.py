import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from sim import Rules
from sim.__main__ import main
from sim.match import Match, openings, play, setup
from sim.run import run


class MatchTests(unittest.TestCase):
    def test_ffa_and_unequal_teams(self):
        for teams in ((4, 4, 9), (None, None, None), (1, 1, 7, 8, None), (9,) * 4 + (1,) * 5):
            with self.subTest(teams=teams):
                w, bots = setup(Match(teams=teams, limit_s=15))
                self.assertEqual(len(w.players), len(teams))
                allies = tuple(
                    i for i, t in enumerate(teams, 1) if i == 1 or (t is not None and t == teams[0])
                )
                self.assertEqual(w.observe(1).allies, allies)
                self.assertEqual(len(bots), len(w.players))
                self.assertFalse(hasattr(bots[1], "world"))
                self.assertFalse(bots[1].grid.solid)
                result = run(w, bots, interval=3)
                self.assertEqual((result["status"], result["winners"]), ("timeout", []))

    def test_replay_and_equal_starting_resources_on_mirror(self):
        cfg = Match(teams=(None,) * 3, terrain="coast", rotation=1, limit_s=33)
        w, c = setup(cfg, seed=12)
        other, _ = setup(cfg, seed=12, reverse=True)
        for n, m in zip(w.nodes.values(), other.nodes.values()):
            self.assertEqual((n.amount, n.kind, n.pos[1]), (m.amount, m.kind, m.pos[1]))
            self.assertEqual(n.pos[0] + m.pos[0], w.grid.width)
        for u, v in zip(w.units.values(), other.units.values()):
            self.assertEqual((u.kind, u.y), (v.kind, v.y))
            self.assertEqual(u.x + v.x, w.grid.width)
        self.assertEqual(play(cfg, seed=12, trace=True), play(cfg, seed=12, trace=True))
        self.assertNotEqual(
            [n.amount for n in w.nodes.values()],
            [n.amount for n in setup(cfg, seed=13)[0].nodes.values()],
        )

    def test_custom_plans_file_and_cli(self):
        book = openings()
        book["plans"]["trial"] = dict(book["plans"]["boom"], workers=[4] * 4)
        book["sites"][0][3] = 71
        book["site_variation"] = 0
        with TemporaryDirectory() as folder:
            path, out = (Path(folder) / name for name in ("opening.json", "game.json"))
            path.write_text(json.dumps(book), encoding="utf8")
            main(
                [
                    "match",
                    "--teams",
                    "1,1,2",
                    "--strategies",
                    "trial,balanced,rush",
                    "--openings",
                    str(path),
                    "--seconds",
                    "65",
                    "--trace",
                    "--stock",
                    "225,275,90,0",
                    "--output",
                    str(out),
                ]
            )
            result = json.loads(out.read_text(encoding="utf8"))
            self.assertEqual(result["players"]["1"]["strategy"], "trial")
            self.assertEqual(result["config"]["stock"], [225, 275, 90, 0])
            self.assertEqual(result["players"]["1"]["produced"]["villager"], 1)
            self.assertEqual(result["events"]["rejected"] if "rejected" in result["events"] else 0, 0)
            self.assertTrue(result["trace"])
        w, _ = setup(Match(), book=book)
        self.assertEqual(w.nodes[-1].amount, 71)

    def test_same_views_same_orders_before_scouting(self):
        w, b = setup(Match(), seed=92)
        fork = w.fork()
        fork.spawn(2, "knight", (w.grid.width - 4, 4))
        self.assertEqual(w.observe(1), fork.observe(1))
        self.assertEqual(b[1](w.observe(1)), b[1](fork.observe(1)))

    def test_lumber_camp_and_mining_camp_persist_as_sites_shift(self):
        # These reduced deposits bring a second site into use early.
        book = openings()
        book["site_variation"] = 0
        for row in book["sites"]:
            if row[0] in ("wood", "gold") and row[1] == 3.5:
                row[3] = 230
        result = play(Match(stock=(1600, 850, 300, 100), limit_s=1125), book=book, seed=9)
        self.assertGreater(result["events"]["depleted"], 0)
        for side in result["players"].values():
            self.assertGreaterEqual(side["built"].get("lumber_camp", 0), 2)
            self.assertGreaterEqual(side["built"].get("mining_camp", 0), 2)
            self.assertGreater(side["age"], 1)
            self.assertGreater(side["totals"]["delivered"][2], 230)
            self.assertLessEqual(side["peak_pop"], 100)

    def test_quick_age_chain_and_exact_construction_time(self):
        # Timing smoke test only. Full-duration economic cases are separate fixtures.
        params = Rules.load().export()
        for row in (*params["types"].values(), *params["techs"].values()):
            row["seconds"] = 1
        rules = Rules.from_dict(params)
        book = openings()
        book["plans"]["balanced"]["workers"] = [5] * 4
        result = play(
            Match(stock=(8000, 8000, 8000, 2000), limit_s=150, interval=2),
            seed=9,
            book=book,
            rules=rules,
            trace=True,
        )
        for k, p in result["players"].items():
            self.assertEqual(p["age"], 4)
            for e in result["trace"]:
                if e["event"] == "researched" and e["owner"] == int(k) and rules.techs[e["item"]].new_age:
                    self.assertEqual(p["era_s"][e["age"]], e["tick"] / 2)

    def test_coast_fishers_and_housing(self):
        result = play(Match(terrain="coast", limit_s=380, stock=(650, 760, 60, 50)), trace=True)
        fishers = {
            e["actor"]
            for e in result["trace"]
            if e["event"] == "spawn" and e["kind_name"] == "fishing_ship"
        }
        self.assertTrue(any(e["event"] == "delivery" and e["actor"] in fishers for e in result["trace"]))
        for p in result["players"].values():
            self.assertTrue(p["built"]["dock"])
            self.assertGreater(p["housing"], 5)

    def test_reject_malformed_scenarios(self):
        for params in (
            dict(teams=[]),
            dict(teams=[2, 2]),
            dict(teams=[True, 2]),
            dict(strategies=["rush"]),
            dict(terrain="ocean"),
            dict(interval=0.6),
            dict(cap=-1),
            dict(stock=(4, 5)),
        ):
            with self.assertRaises(ValueError):
                Match(**params)
        with self.assertRaises(ValueError):
            setup(replace(Match(), strategies=["elephant", "rush"]))
        with self.assertRaises(ValueError):
            setup(Match(), book=dict(openings(), house="bogus"))
        with self.assertRaises(ValueError):
            setup(Match(), book=dict(openings(), site_variation=2))
