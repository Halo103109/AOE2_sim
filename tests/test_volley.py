import copy
import unittest

from sim import Grid, Rules, Slot, World
from sim.volley import Volleys

RULES = Rules.load()
CFG = {"weapons": {"tower": {"every": 2, "max_extra": 3,
                             "weights": {"archer": 2, "villager": 1}, "anonymous": 1}}}


def world(garrison=0, kind="tower"):
    w = World(Grid.plain(40, 40), [Slot(1), Slot(2)], rules=RULES, hz=2, trace=False)
    tower = w.units[w.spawn(1, kind, (10, 10), garrison=garrison)]
    return w, tower


def enter(w, host, kind):
    v = w.units[w.spawn(host.owner, kind, (20 + len(w.units), 20))]
    v.inside, host.capacity_used = host.id, host.capacity_used + 1
    return v


class VolleyTests(unittest.TestCase):
    def setUp(self):
        self.v = Volleys(copy.deepcopy(CFG))

    def count(self, w, u):
        return self.v.count(w, u, w.spec(u))

    def test_empty_uses_spec_shots_and_base_override(self):
        w, t = world()
        self.assertEqual(self.count(w, t), w.spec(t).shots)
        zero = Volleys({"weapons": {"tower": {"base": 0, "every": 1, "max_extra": 0}}})
        self.assertEqual(zero.count(w, t, w.spec(t)), 0)

    def test_weights_per_kind_and_unlisted_zero(self):
        w, t = world()
        enter(w, t, "archer")
        self.assertEqual(self.count(w, t), 1 + 1)        # 2 // 2
        enter(w, t, "villager")
        self.assertEqual(self.count(w, t), 1 + 1)        # 3 // 2
        enter(w, t, "militia")                           # unlisted -> 0
        self.assertEqual(self.count(w, t), 1 + 1)
        enter(w, t, "villager")
        self.assertEqual(self.count(w, t), 1 + 2)

    def test_default_weight_one_and_cap(self):
        v = Volleys({"weapons": {"tower": {"every": 1, "max_extra": 2}}})
        w, t = world()
        for kind in ("militia", "archer", "villager"):
            enter(w, t, kind)
        self.assertEqual(v.count(w, t, w.spec(t)), 1 + 2)

    def test_anonymous_vs_real_no_double_count(self):
        w, t = world(garrison=2)
        self.assertEqual(self.count(w, t), 1 + 1)        # 2 anonymous * 1
        enter(w, t, "archer")                            # capacity 3: 2 anon + archer
        self.assertEqual(self.count(w, t), 1 + 2)        # (2 + 2) // 2
        heavy = Volleys({"weapons": {"tower": {"every": 1, "max_extra": 9, "anonymous": 0,
                                               "weights": {}}}})
        self.assertEqual(heavy.count(w, t, w.spec(t)), 1)

    def test_exit_and_dead_not_counted(self):
        w, t = world()
        a = enter(w, t, "archer")
        b = enter(w, t, "archer")
        self.assertEqual(self.count(w, t), 1 + 2)
        a.inside, t.capacity_used = 0, t.capacity_used - 1
        self.assertEqual(self.count(w, t), 1 + 1)
        b.hp = 0                                         # still listed, not yet removed
        self.assertEqual(self.count(w, t), 1)

    def test_unconfigured_keeps_old_rule_and_no_mutation(self):
        w, c = world(garrison=5, kind="castle")
        spec = w.spec(c)
        before = (c.capacity_used, len(w.units), w.tick)
        self.assertEqual(self.v.count(w, c, spec), spec.shots + 5 // 2)
        self.assertEqual((c.capacity_used, len(w.units), w.tick), before)
        self.assertEqual(self.v.state(), {})

    def test_bind_checks_types(self):
        w, _ = world()
        self.assertIs(self.v.bind(w), self.v)
        for bad in ({"weapons": {"nope": {"every": 1, "max_extra": 0}}},
                    {"weapons": {"tower": {"every": 1, "max_extra": 0, "weights": {"nope": 1}}}}):
            with self.assertRaises(ValueError):
                Volleys(bad).bind(w)

    def test_invalid_settings(self):
        ok = {"every": 1, "max_extra": 0}
        bad = [None, {}, {"weapons": []}, {"weapons": {}, "x": 1},
               {"weapons": {"": ok}}, {"weapons": {"tower": []}},
               {"weapons": {"tower": {"every": 1}}}, {"weapons": {"tower": {"max_extra": 0}}},
               {"weapons": {"tower": {**ok, "every": 0}}},
               {"weapons": {"tower": {**ok, "max_extra": -1}}},
               {"weapons": {"tower": {**ok, "base": -1}}},
               {"weapons": {"tower": {**ok, "base": True}}},
               {"weapons": {"tower": {**ok, "every": 1.0}}},
               {"weapons": {"tower": {**ok, "anonymous": -1}}},
               {"weapons": {"tower": {**ok, "weights": []}}},
               {"weapons": {"tower": {**ok, "weights": {"archer": -1}}}},
               {"weapons": {"tower": {**ok, "weights": {"": 1}}}},
               {"weapons": {"tower": {**ok, "extra": 1}}}]
        for settings in bad:
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                Volleys(settings)


if __name__ == "__main__":
    unittest.main()
