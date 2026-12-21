"""Rendering combat is passive and restricted to the referee."""
import json
import unittest

from sim import Grid, Order, Slot, World
from sim.viewer import frame


class RefereeTests(unittest.TestCase):
    def test_impact_survives_trace_off_and_no_observer_side_effects(self):
        effects = [dict(name='march', source='militia', targets=['archer'], radius=2, speed=1.3)]
        settings = dict(auras=dict(effects=effects), projectiles=dict(default=dict(spread=.005)))
        w = World(Grid.plain(30, 24), [Slot(1), Slot(2), Slot(3)], trace=False, systems=settings)
        a = w.spawn(1, 'archer', (8, 8))
        w.spawn(1, 'militia', (8, 9))
        w.spawn(2, 'knight', (12, 8))
        w.spawn(3, 'knight', (24, 15))
        w.issue({1: [Order(a, 'guard')]})
        control = w.fork()
        frames = []
        for _ in range(8):
            w.step()
            control.step()
            views = frame(w)['views']
            frames.append(views['ref'])
            for key in ('flights', 'impacts', 'auras'):
                self.assertTrue(all(key not in views[name] for name in ('1', '2', '3')))
                self.assertNotIn(key, json.dumps(frame(w, seat=3)))
            self.assertEqual(w.checksum(), control.checksum())
        self.assertEqual(w.events, [])
        self.assertEqual(frames[0]['auras'][0]['affected'], [(8, 8)])
        self.assertTrue(any(f['flights'] for f in frames))
        self.assertEqual([i['result'] for f in frames for i in f['impacts']], ['hit'])
        self.assertFalse(frames[-1]['impacts'])

    def test_legacy_frames_have_no_extra_keys(self):
        w = World(Grid.plain(10, 10), [Slot(1)])
        self.assertFalse({'auras', 'flights', 'impacts'} & frame(w)['views']['ref'].keys())
