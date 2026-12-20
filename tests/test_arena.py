import json
from contextlib import redirect_stderr
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim.__main__ import main
from sim.arena import Arena, Army, play, series, setup
from sim.run import run
from sim.rules import Rules


class ArenaTests(unittest.TestCase):
    def test_teams_share_the_normal_runner(self):
        config = Arena(Army("knight:4,crossbowman:6", "focus"),
                       Army({"spearman": 9, "archer": 3}, "kite"), jitter=.25)
        a = play(config, seed=66, trace=True)
        w, bots = setup(config, seed=66)
        b = run(w, bots)
        self.assertEqual(a["players"], b["players"])
        self.assertEqual(a["trace"], w.events)
        self.assertTrue(a["events"]["damage"])
        self.assertEqual(a["status"], "win")
        for k, army in enumerate([config.left, config.right], 1):
            side = a["players"][str(k)]
            for kind, n in army.roster:
                self.assertEqual(n, side["alive"].get(kind, 0)+side["lost"].get(kind, 0))

    def test_mirrors_and_repeats(self):
        config = Arena(Army("knight:3"), Army("pikeman:6"), terrain="choke", gap=2, jitter=.2)
        pairs = series(config, seed=21, repeats=3)
        self.assertEqual(pairs["games"], 6)
        self.assertEqual(sum(pairs["counts"].values()), 6)
        self.assertEqual([r["seed"] for r in pairs["rows"]], [21, 21, 22, 22, 23, 23])
        x, _ = setup(config, seed=21)
        y, _ = setup(config, seed=21, reverse=True)
        self.assertEqual(sum(row.count("#") == 0 for row in x.grid.rows), 2)
        for uid, a in x.units.items():
            self.assertAlmostEqual(a.x+y.units[uid].x, x.grid.width)
            self.assertAlmostEqual(a.y, y.units[uid].y)

    def test_units_cannot_be_silently_substituted(self):
        self.assertRaises(ValueError, Army, "knight:0")
        self.assertRaises(ValueError, Army, "knight,knight")
        for unit in ("castle", "galley", "misspelt"):
            self.assertRaises(ValueError, setup, Arena(Army(unit), Army("archer"), terrain="open"))
        self.assertRaises(ValueError, series, Arena(Army("archer"), Army("militia")), repeats=0)

    def test_land_and_water_share_rules(self):
        a = play(Arena(Army("galley:3"), Army("fire_ship:2")))
        b = play(Arena(Army("knight:3,galley:2"), Army("galley:2,pikeman:4")))
        self.assertEqual(a["fingerprint"], b["fingerprint"])
        self.assertGreater(a["events"]["fire"], 0)
        self.assertGreater(b["events"]["damage"], 0)

    def test_cap_and_asymmetric_upgrades(self):
        config = Arena(Army("archer", "guard", ("fletching",)), Army("archer", "guard"))
        w, _ = setup(config)
        self.assertEqual(w.players[1].types["archer"].reach, w.players[2].types["archer"].reach+1)
        self.assertEqual(play(replace(config, limit_s=3))["status"], "timeout")

    def test_custom_rule_document_and_cli_output(self):
        with TemporaryDirectory() as temp:
            out = Path(temp)/"combat.json"
            src = Path(temp)/"rules.json"
            data = Rules.load().export()
            data["types"]["custom"] = dict(data["types"]["knight"], hp=245)
            src.write_text(json.dumps(data), encoding="utf8")
            args = ["arena", "--left", "custom", "--right", "militia",
                    "--rules", str(src), "--output", str(out), "--trace"]
            main(args)
            result = json.loads(out.read_text(encoding="utf8"))
            self.assertEqual(result["winners"], [1])
            self.assertTrue(result["trace"])
            with redirect_stderr(StringIO()):
                self.assertRaises(SystemExit, main, args)
            self.assertEqual(result, json.loads(out.read_text(encoding="utf8")))
