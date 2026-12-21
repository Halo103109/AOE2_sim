"""Count damage, not only successful accuracy draws, on paired paths."""
import io
import json
from contextlib import redirect_stdout
import unittest

from sim import Rules
from sim.motion_probe import compare, main


class ProbeTests(unittest.TestCase):
    def test_same_release_across_five_moves(self):
        r = Rules.load()
        row = compare(r, "archer", "knight", 3.5, 10, count=1)
        self.assertEqual(row["accurate"], 1)
        self.assertEqual(row["legacy"]["motion_disagreements"], 0)
        self.assertEqual(row["swept"]["motion_disagreements"], 1)
        self.assertEqual(row["swept"]["damage_branches"],
                         dict(still=1, toward=1, away=0, cross_a=0, cross_b=0))
        self.assertTrue(all(type(n) is int for n in row["legacy"]["damage_branches"].values()))
        with redirect_stdout(io.StringIO()) as out:
            main(["--stdout-only", "--count", "1"])
        self.assertEqual(json.loads(out.getvalue())["rows"], [row])

    def test_bad_accuracy_can_still_graze(self):
        doc = Rules.load().export()
        doc["types"]["archer"]["accuracy"] = 0
        row = compare(Rules.from_dict(doc), "archer", "knight", 3.5, 10, count=2, spread=.01)
        self.assertEqual(row["accurate"], 0)
        self.assertEqual(row["legacy"]["damage_branches"]["still"], 0)
        self.assertEqual(row["swept"]["damage_branches"]["still"], 2)

    def test_reject_uncontrolled_or_invalid_release(self):
        r = Rules.load()
        for shooter, gap in (("knight", 1), ("archer", 17), ("archer", 0)):
            with self.subTest(shooter=shooter, gap=gap), self.assertRaises(ValueError):
                compare(r, shooter, "knight", gap, 4, count=1)
        for cfg in (dict(count=True), dict(count=0), dict(seed=-1), dict(spread=0)):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                compare(r, "archer", "knight", 3.5, 4, **cfg)
