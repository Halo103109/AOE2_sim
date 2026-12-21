"""Controlled branches share everything until their projectile is released."""
import json
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.projectiles import Flight


def duel(*, hz=4, seed=0, cfg=None, field=None, point=(14, 12), techs=(), **values):
    data = Rules.load().export()
    data['types']['archer'].update(dict(attack=12, windup=0, projectile=7, sight=12, reach=9,
                                        accuracy=1, reload=8) | values)
    systems = {'timing': {}, 'projectiles': {'weapons': {'archer': cfg or {}}}}
    if field:
        systems['battlefield'] = {'weapons': {'archer': field}}
    w = World(Grid.plain(40, 30), [Slot(1, techs=techs), Slot(2), Slot(3)],
              rules=Rules.from_dict(data), seed=seed, hz=hz, systems=systems)
    a = w.spawn(1, 'archer', (10, 12))
    b = w.spawn(2, 'knight', point)
    w.issue({1: [Order(a, 'attack', w.contact_id(1, b))]})
    return w, a, b


def events(w, name):
    return [e for e in w.events if e['event'] == name]


def finish(w):
    for _ in range(100):
        if not w.shots:
            return events(w, 'impact')
        w.step()
    raise AssertionError('flight did not finish')


class AimingTests(unittest.TestCase):
    def test_four_directions_from_one_release(self):
        for hz in (4, 10, 20):
            ref, a, b = duel(hz=hz)
            ref.step()
            self.assertIsInstance(ref.shots[0], Flight)
            for point, expected in [(None, True), ((9, 12), True), ((35, 12), False),
                                    ((14, 27), False), ((14, 3), False)]:
                with self.subTest(hz=hz, point=point):
                    w = ref.fork()
                    if point:
                        w.issue({2: [Order(b, 'move', point=point)]})
                    impact, = finish(w)
                    self.assertEqual(w.units[b].hp < 100, expected)
                    self.assertEqual(impact['result'], 'hit' if expected else 'miss')
                    if expected:
                        # Collision occurs at first contact, not at the tick boundary.
                        speed = 1.35 if point else 0
                        t = (impact['tick'] - 1 - ref.tick + impact['fraction']) / hz
                        self.assertAlmostEqual(t, (4-.38)/(7+speed))
            self.assertEqual(ref.units[b].hp, 100)

    def test_constant_velocity_lead_is_not_homing(self):
        for hz in (4, 10, 20):
            for lead in (True, False):
                w, a, b = duel(hz=hz, cfg={'lead': lead}, windup=.35)
                w.issue({2: [Order(b, 'move', point=(14, 27))]})
                while not w.shots:
                    w.step()
                turned = w.fork()
                turned.issue({2: [Order(b, 'move', point=(14, 2))]})
                stop = w.fork()
                stop.issue({2: [Order(b, 'idle')]})
                self.assertEqual(finish(w)[0]['result'], 'hit' if lead else 'miss')
                self.assertEqual(finish(turned)[0]['result'], 'miss')
                self.assertEqual(finish(stop)[0]['result'], 'miss' if lead else 'hit')

    def test_last_visible_location_no_hidden_velocity(self):
        shots = []
        for destination in ((24, 12), (24, 17)):
            w, a, b = duel(sight=4, cfg={'lead': True})
            w.step({2: [Order(b, 'move', point=destination)]})
            self.assertFalse(w.observe(1).visible)
            self.assertEqual(w.shots[0].aim, (14, 12))
            shots.append(w.shots[0])
        self.assertEqual(*shots)

    def test_accuracy_gate_and_lead_gate_are_independent(self):
        cfg = dict(lead_tech='forging', accuracy_tech='scale')
        for techs in ((), ('scale',), ('forging',), ('scale', 'forging')):
            w, a, b = duel(cfg=cfg, techs=techs, accuracy=0.0)
            w.step({2: [Order(b, 'move', point=(14, 27))]})
            launch, = events(w, 'launch')
            self.assertEqual(launch['accurate'], 'scale' in techs)
            self.assertEqual(launch['intended'][1] > w.units[b].y, 'forging' in techs)
            self.assertEqual(f'scatter:{a}' in w.streams, 'scale' not in techs)

    def test_forced_deviation_has_physical_landing_and_can_still_hit(self):
        w, a, b = duel(accuracy=0, cfg={'spread': .01})
        w.step()
        self.assertFalse(events(w, 'launch')[0]['accurate'])
        self.assertNotEqual(w.shots[0].aim, (14, 12))
        self.assertEqual(finish(w)[0]['target'], b)
        w, a, b = duel(accuracy=0, cfg={'spread': 1, 'mode': 'ground'})
        w.step()
        landing = w.shots[0].aim
        self.assertNotEqual(landing, (14, 12))
        bystander = w.spawn(3, 'militia', landing)
        impact, = finish(w)
        self.assertEqual((impact['target'], impact['result']), (bystander, 'indirect'))
        self.assertEqual(w.units[b].hp, 100)


class CollisionTests(unittest.TestCase):
    def test_line_stops_arc_flies_over_piercing_hits_each_once(self):
        for mode in ('line', 'ground', 'pierce'):
            w, a, b = duel(cfg={'mode': mode}, projectile=1.5, hz=10)
            other = w.spawn(3, 'militia', (12, 12))
            friend = w.spawn(1, 'militia', (11, 12))
            w.step()
            hits = [row['target'] for row in finish(w)]
            expected = {'line': [other], 'ground': [b], 'pierce': [other, b]}
            self.assertEqual(hits, expected[mode])
            self.assertEqual(w.units[friend].hp, 40)
            self.assertEqual(len(events(w, 'damage')), len(hits))

    def test_final_fraction_not_a_whole_tick(self):
        # A ground weapon takes 0.226 s. A runner covers 0.305 tiles in that
        # interval but 0.675 by the end of a 2 Hz tick. The first is a hit.
        w, a, b = duel(hz=2, cfg={'mode': 'ground'}, projectile=17.7)
        w.step()
        w.step({2: [Order(b, 'move', point=(14, 23))]})
        row, = events(w, 'impact')
        self.assertEqual(row['result'], 'hit')
        self.assertAlmostEqual(row['fraction'], 8/17.7)
        self.assertGreater(w.units[b].y-12, w.spec(w.units[b]).radius)

    def test_splash_after_shooter_death_includes_near_miss_not_double_hit(self):
        cfg = {'mode': 'ground'}
        field = dict(radius=1.5, falloff='flat', on_miss='splash')
        w, a, b = duel(cfg=cfg, field=field)
        other = w.spawn(3, 'militia', (15, 12))
        w.step()
        w.kill(w.units[a], b)
        fork = w.fork()
        hit, = finish(w)
        self.assertEqual(hit['target'], b)
        self.assertEqual([key for key, _ in hit['splash']], [other])
        self.assertEqual(len(events(w, 'damage')), 2)
        fork.issue({2: [Order(b, 'move', point=(14, 25))]})
        miss, = finish(fork)
        self.assertIsNone(miss['target'])
        self.assertEqual(miss['result'], 'indirect')
        self.assertCountEqual([key for key, _ in miss['splash']], [b, other])

    def test_piercing_tail_and_fork_midflight(self):
        w, a, b = duel(cfg=dict(mode='pierce', extension=2), projectile=2, hz=10)
        tail = w.spawn(3, 'militia', (15, 12))
        w.step()
        while not events(w, 'impact'):
            w.step()
        clone = w.fork()
        self.assertEqual(w.checksum(), clone.checksum())
        self.assertEqual([x['target'] for x in finish(w)], [b, tail])
        self.assertEqual(finish(clone), events(w, 'impact'))
        self.assertEqual(w.checksum(), clone.checksum())
        # The tail is hit before the bolt reaches the end of its extension.
        self.assertEqual(w.events, clone.events)
        rows = json.loads(json.dumps(w.events))
        damage = [e for e in rows if e['event'] == 'damage']
        self.assertEqual([(e['target'], e['damage']) for e in damage], [(b, 10), (tail, 11)])
        launch, = events(w, 'launch')
        end, = events(w, 'flight_end')
        self.assertEqual((end['missile'], end['tick'], end['contacts']),
                         (launch['missile'], launch['impact'], 2))
        self.assertGreater(end['tick'], damage[-1]['tick'])
        self.assertEqual(rows[-1], end)

    def test_multi_shot_no_coupling_or_damage_at_launch(self):
        w, a, b = duel(accuracy=.5, shots=4, projectile=100)
        w.step()
        self.assertEqual(len(w.shots), 4)
        self.assertEqual(len(events(w, 'damage')), 0)
        self.assertEqual(len({s.key for s in w.shots}), 4)
        self.assertEqual(events(w, 'fire')[0]['shots'], 4)
        self.assertEqual(len(finish(w)), 4)

    def test_invalid_configs(self):
        for cfg in ({'lead': 1}, {'radius': -1}, {'mode': 'fake'}, {'accuracy_tech': 'no'},
                    {'mode': 'ground', 'extension': 1}, {'lead_tech': 'forging', 'lead': True},
                    {'spread': 0}, {'incidental': 2}, {'unknown': 1}):
            with self.subTest(cfg), self.assertRaises(ValueError):
                duel(cfg=cfg)
        with self.assertRaises(ValueError):
            duel(cfg={'mode': 'pierce'}, field={'radius': 2})
