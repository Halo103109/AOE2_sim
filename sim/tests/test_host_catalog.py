"""Raw DE object classes, search sets and line membership are different domains."""
from unittest import TestCase

from sim import Grid, Slot, World
from sim.per import Seat
from sim.per.host_catalog import Catalog
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


def data(value):
    return dict(schema="sim.catalog.index.v1", techs={}, lines={},
                types={"farm": dict(id=50, class_id=value)})


class HostCatalogTests(TestCase):
    def test_profile_class_takes_priority_over_building_inference(self):
        catalog = Catalog(index=data(49))
        self.assertEqual(catalog.classes[50], 949)
        self.assertIn(50, catalog.object_ids(949))
        self.assertNotIn(50, catalog.object_ids(903))
        self.assertNotEqual(catalog.digest, Catalog(index=data(3)).digest)
        self.assertEqual(Catalog().classes[50], 903)
        for value in (-1, True, 1.5, "49", 70, None):
            with self.assertRaisesRegex(ScriptError, "invalid catalog class"):
                Catalog(index=data(value))

    def test_spearman_set_counts_and_selects_only_present_variants(self):
        catalog = Catalog()
        self.assertEqual(catalog.object_ids(991), (93, 358))
        self.assertNotIn(991, catalog.objects)
        self.assertNotIn(991, catalog.lines)
        grid = Grid.plain(36, 28)
        seat = Seat(1, grid.rows, {1: (5, 7), 2: (30, 20)})
        w = World(grid, [Slot(1), Slot(2)])
        w.spawn(1, "town_center", (5, 7))
        w.spawn(2, "town_center", (30, 20))
        for n, name in enumerate(("spearman", "militia", "pikeman", "spearman")):
            w.spawn(1, name, (9.5+n, 7.5))
        ai = HostController(script("""
            (defrule (unit-type-count spearman-set == 3) =>
                (up-full-reset-search)
                (up-find-local c: spearman-set c: 8)
                (up-get-search-state 61)
                (up-get-fact unit-type-count 991 71))"""), seat, catalog=catalog)
        self.assertEqual(ai(w.observe(1)), ())
        self.assertEqual(ai.goals[71], 3)
        self.assertEqual(len(ai.state.memory["lists"][1]), 3)
        self.assertFalse(ai.state.approximations)
