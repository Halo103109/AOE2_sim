"""Work animation must never become a window onto another seat's orders."""
import unittest

from sim import Grid, Order, Rules, Slot, World


class WorkSight(unittest.TestCase):
    def begin(self, observer=11, worker=13.5, *, hidden=False):
        w = World(Grid.plain(40, 20), [Slot(3), Slot(7, age=3, stock=(0, 500, 0, 150)), Slot(8)])
        knight = w.spawn(3, "knight", (observer, 10))
        if hidden:
            w.spawn(7, "villager", (39, 10))
        builder = w.spawn(7, "villager", (worker, 10))
        w.spawn(7, "villager", (13.5, 11))
        self.assertFalse(
            w.issue({7: [Order(builder, "build", item="town_center", point=(16, 10))]})[0][2]
        )
        w.observe(3)
        return w, knight, builder

    def test_reveals_actual_work_only_and_uses_local_handles(self):
        for hidden in (True, False):
            w, _, u = self.begin(hidden=hidden)
            self.assertFalse(w.observe(3).building_workers)
            w.step()
            handle = w.contact_id(3, u)
            self.assertNotEqual(handle, u)
            v = w.observe(3)
            self.assertEqual(v.building_workers, (handle,))
            self.assertFalse(w.observe(7).building_workers)
            self.assertFalse(w.observe(8).building_workers)
            self.assertTrue(set(v.building_workers).issubset({c.id for c in v.visible}))
            self.assertTrue(all(not hasattr(c, "order") for c in v.visible))
            if hidden:
                previous = v
            else:
                self.assertEqual(previous, v)
            clone = w.fork()
            self.assertEqual(clone.observe(3), v)
            self.assertEqual(w.checksum(), clone.checksum())
            w.issue({7: [Order(u, "idle")]})
            self.assertEqual(w.observe(3), v)
            w.step()
            self.assertFalse(w.observe(3).building_workers)
            clone.step()
            self.assertEqual(clone.observe(3).building_workers, (handle,))

    def test_worker_approaching_and_hidden_site(self):
        w, _, u = self.begin(worker=11.5)
        pos = w.units[u].pos
        w.step()
        self.assertNotEqual(pos, w.units[u].pos)
        self.assertFalse(w.observe(3).building_workers)
        w, _, u = self.begin(observer=8)
        same = w.fork()
        same.issue({7: [Order(u, "idle")]})
        for _ in range(7):
            w.step()
            same.step()
            self.assertEqual(w.observe(3), same.observe(3))
            self.assertFalse(w.observe(3).building_workers)
        self.assertNotEqual(w.observe(7), same.observe(7))

    def test_entering_and_leaving_sight_dont_retain_a_hidden_task(self):
        w, k, u = self.begin(observer=8.9)
        w.step({3: [Order(k, "move", point=(11, 10))]})
        self.assertIn("town_center", {v.kind for v in w.observe(3).visible})
        self.assertFalse(w.observe(3).building_workers)
        w.step()
        self.assertTrue(w.observe(3).building_workers)
        w.advance({3: [Order(k, "move", point=(1, 10))]}, until=5)
        self.assertTrue(w.observe(3).memory)
        self.assertFalse(w.observe(3).building_workers)
        w.spawn(8, "knight", (10, 10))
        self.assertFalse(w.observe(8).building_workers)
        w.step()
        self.assertTrue(w.observe(8).building_workers)

    def test_reseeding_indistinguishable_from_other_construction(self):
        d = Rules.load().export()
        d["supplies"]["farm"] = ["food", 1]
        w = World(Grid.plain(36, 18), [Slot(1, stock=(0, 60, 0, 0)), Slot(2)], rules=Rules.from_dict(d))
        w.spawn(2, "knight", (16, 9))
        w.spawn(1, "town_center", (4, 8))
        w.spawn(1, "mill", (10, 9))
        field = w.spawn(1, "farm", (13, 9))
        a = w.spawn(1, "villager", (13, 9))
        b = w.spawn(1, "villager", (14, 10))
        resource = next(u.resource_id for u in w.observe(1).own if u.id == field)
        w.advance({1: [Order(a, "gather", resource)]}, until=25)
        self.assertFalse(w.observe(2).building_workers)
        w.step({1: [Order(b, "renew", field)]})
        self.assertEqual(w.observe(2).building_workers, (w.contact_id(2, b),))
