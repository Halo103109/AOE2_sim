"""Filtering applies only to secondary damage, at the actual position on impact."""
import unittest

from sim import Grid, Slot, World
from sim.battlefield import Battlefield
from sim.model import Shot


class BlastTests(unittest.TestCase):
    def setUp(self):
        self.w = w = World(Grid.plain(32, 24), [Slot(1), Slot(2), Slot(3, team=3)])
        ram = w.spawn(1, 'ram', (6, 8))
        self.direct = w.spawn(2, 'house', (8, 8))
        self.extra = w.spawn(2, 'house', (10, 8))
        self.mobile = w.spawn(3, 'militia', (8, 9.4))
        self.friend = w.spawn(1, 'militia', (8, 6.6))
        self.shot = Shot(0, ram, 1, 'ram', self.direct, 1, (8, 8), -1)

    def hits(self, *, position=None, **kw):
        bf = Battlefield({'weapons': {'ram': dict(radius=1.5, falloff='flat', **kw)}})
        return [s.target for s in bf.splash(self.w, self.shot, position=position)]

    def test_structure_only_and_no_duplicate_primary(self):
        self.assertCountEqual(self.hits(), [self.extra, self.mobile])
        self.assertEqual(self.hits(target_groups=['structures']), [self.extra])
        self.assertEqual(self.hits(target_groups=['structures'], distance='center'), [])
        self.assertEqual(self.hits(target_groups=['mobile']), [self.mobile])
        self.assertCountEqual(self.hits(target_groups=['mobile'], friendly_fire='own'),
                              [self.mobile, self.friend])

    def test_time_of_impact(self):
        pos = lambda u: (8, 12) if u.id == self.mobile else u.pos
        self.assertEqual(self.hits(position=pos), [self.extra])

    def test_config_errors(self):
        for options in (dict(target_groups=['land', 'land']), dict(target_groups='any'),
                        dict(distance='diagonal')):
            with self.subTest(options), self.assertRaises(ValueError):
                self.hits(**options)
