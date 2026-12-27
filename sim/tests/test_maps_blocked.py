"""Only a seat's memory may label the destination of a blocked event."""
import json
from types import SimpleNamespace
from unittest import TestCase

from sim.map import Grid
from sim.maps.diagnostics import _block_window, _record_block


class MovementSummaryTests(TestCase):
    def setUp(self):
        self.grid = Grid.plain(4, 2)
        self.grid.explored = ("0100", "0110")
        self.grid.set_forest({(0, 0), (1, 0)})
        other = Grid.plain(4, 2)
        other.explored = ("1111", "1111")
        self.ctrl = {1: SimpleNamespace(seat=SimpleNamespace(grid=self.grid)), 2: SimpleNamespace(grid=other)}
        self.before = {10: (1, (3.4, 1), True, "villager"), 20: (2, (1, 1), False, "archer")}
        self.all = _block_window(self.ctrl)
        self.tail = _block_window(self.ctrl)

    def hit(self, at, actor, dest):
        evt = dict(tick=at, actor=actor, destination=dest, event="blocked")
        windows = (self.all, self.tail) if at > 4 else (self.all,)
        _record_block(evt, self.before, self.ctrl, *windows)

    def test_no_coordinate_or_hidden_tree_in_an_actor_summary(self):
        self.hit(3, 10, (0.5, 0.5))
        self.hit(4, 10, (1.7, 0.99))
        self.hit(5, 10, (1.7, 0.99))
        self.hit(5, 20, (1.7, 0.99))
        self.hit(6, 10, (2.1, 1.2))
        a, b = self.all["seats"].values()
        self.assertEqual(a["first"], dict(tick=3, kind="villager", returning=True, destination="unexplored"))
        self.assertEqual(a["events"], 4)
        self.assertEqual(a["returning"], 4)
        self.assertEqual(a["byKind"], {"villager": 4})
        self.assertEqual(a["byDestination"], {"unexplored": 1, "knownTree": 2, "exploredOther": 1})
        self.assertEqual(b["byDestination"], {"exploredOther": 1})
        self.assertEqual(b["returning"], 0)
        self.assertEqual(self.tail["seats"][1]["events"], 2)
        self.assertEqual(self.tail["seats"][1]["first"]["tick"], 5)
        self.assertNotIn("1.7", json.dumps(self.all))
        self.assertNotIn("actor", json.dumps(self.all))

    def test_no_previous_owner_or_missing_endpoint(self):
        self.before[30] = (0, None, False, "wolf")
        self.hit(1, 30, (1, 0))
        self.hit(5, 40, (1, 0))
        self.assertEqual(self.all["unassigned"], 2)
        self.assertEqual(self.tail["unassigned"], 1)
        for point in (None, (-1, 0), (4, 0), (0, 2), (False, 0), (float("nan"), 0)):
            self.hit(6, 20, point)
        self.assertEqual(self.all["seats"][2]["byDestination"], {"unavailable": 6})
        self.assertIsNone(self.all["seats"][1]["first"])

    def test_changing_visibility_does_not_relabel_an_earlier_failure(self):
        self.hit(4, 10, (0.5, 0.5))
        self.grid.explored = ("1100", "0110")
        self.hit(5, 10, (0.5, 0.5))
        self.grid.set_forest(())
        self.hit(6, 10, (0.5, 0.5))
        row = self.all["seats"][1]
        self.assertEqual(row["byDestination"], {"exploredOther": 1, "knownTree": 1, "unexplored": 1})
        self.assertEqual(self.tail["seats"][1]["first"]["destination"], "knownTree")
        self.assertEqual(row["first"]["destination"], "unexplored")
