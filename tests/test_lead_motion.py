"""Black-box World tests for moving lead, tech gating, continuous sight, and post-launch evasion."""
from __future__ import annotations

import unittest

from sim import Grid, Order, Rules, Slot, World


def _world(*, hz=4, seed=0, cfg=None, rules=None, slots=None, grid=None, extra=None):
    systems = {'timing': {}, 'projectiles': {'weapons': {'archer': cfg or {}}}, **(extra or {})}
    return World(grid or Grid.plain(40, 30), slots or [Slot(3, team=1), Slot(7, team=2), Slot(11, team=3)],
                 rules=rules or Rules.load(), seed=seed, hz=hz, systems=systems)


def _match(start=(14, 11.2), dest=(14, 25), *, atk=3, dfd=7, origin=(10, 12), scouts=(), **kw):
    w = _world(**kw)
    a, b = w.spawn(atk, 'archer', origin), w.spawn(dfd, 'knight', start)
    extras = [w.spawn(owner, kind, pos) for owner, kind, pos in scouts]
    intents = {atk: [Order(a, 'attack', w.contact_id(atk, b))]}
    if dest is not None:
        intents[dfd] = [Order(b, 'move', point=dest)]
    w.issue(intents)
    return (w, a, b, *extras) if scouts else (w, a, b)


def _events(w, name):
    return [e for e in w.events if e['event'] == name]


def _step_to_launch(w, *, seen=0):
    for _ in range(120):
        w.step()
        if len(launches := _events(w, 'launch')) > seen:
            return launches[-1]
    raise AssertionError('expected projectile launch')


def _finish(w):
    for _ in range(120):
        if not w.shots:
            return _events(w, 'impact')[-1]
        w.step()
    raise AssertionError('flight did not finish')


def _fork_move(ref, owner, actor, dest):
    w = ref.fork()
    if dest is not None:
        w.issue({owner: [Order(actor, 'move', point=dest)]})
    return w, _finish(w)


def _sees(w, viewer, owner):
    return any(c.owner == owner for c in w.observe(viewer).visible)


class LeadMotionTests(unittest.TestCase):
    def test_lead_toggle_and_post_launch_evasion_branches(self):
        for hz in (4, 10, 20):
            for lead in (False, True):
                ref, _, b = _match(hz=hz, seed=0, cfg={'lead': lead})
                launch = _step_to_launch(ref)
                self.assertTrue(launch['accurate'])
                kx, ky = ref.units[b].pos
                self.assertEqual(launch['intended'][1] > ky, lead)
                branches = [('steady', None, lead), ('reverse', (14, 2), False),
                            ('brake_move', (kx, ky + 0.12), not lead), ('turn_radial', (10, ky), not lead)]
                for label, dest, expect_hit in branches:
                    with self.subTest(hz=hz, lead=lead, branch=label):
                        w, imp = _fork_move(ref, 7, b, dest)
                        self.assertEqual(imp['result'], 'hit' if expect_hit else 'miss')
                        self.assertEqual(w.units[b].hp, 98 if expect_hit else 100)
                self.assertEqual(ref.units[b].hp, 100)

    def test_longitudinal_vs_lateral_and_pre_launch_motion_changes(self):
        for hz in (4, 10, 20):
            for lead in (False, True):
                for kind, start, dest, expect_hit in (('approach', (14.4, 12), (10, 12), True),
                                                      ('retreat', (13.4, 12), (30, 12), lead)):
                    with self.subTest(hz=hz, lead=lead, kind=kind):
                        w, _, b = _match(start, dest, hz=hz, seed=0, cfg={'lead': lead})
                        launch = _step_to_launch(w)
                        self.assertTrue(launch['accurate'])
                        bx = w.units[b].x
                        if lead:
                            self.assertTrue(launch['intended'][0] < bx if kind == 'approach'
                                            else launch['intended'][0] > bx)
                        else:
                            self.assertEqual(launch['intended'][0], bx)
                        self.assertEqual(_finish(w)['result'], 'hit' if expect_hit else 'miss')

            # Fork led longitudinal retreat: radial reversal stays in line; lateral sidestep dodges.
            ref, _, b = _match((13.4, 12), (30, 12), hz=hz, seed=0, cfg={'lead': True})
            _step_to_launch(ref)
            for label, dest, expect_hit in (('keep_retreat', None, True), ('reverse_charge', (10, 12), True),
                                            ('sidestep_lateral', (ref.units[b].x, 25), False)):
                with self.subTest(hz=hz, retreat_branch=label):
                    self.assertEqual(_fork_move(ref, 7, b, dest)[1]['result'], 'hit' if expect_hit else 'miss')

            # Pre-launch direction change and stop during windup update observed velocity before release.
            base, _, b = _match((14, 11.4), (14, 25), hz=hz, seed=0, cfg={'lead': True})
            while base.tick < base.ticks(0.35):
                base.step()
            self.assertFalse(base.shots)
            pre_rev = base.fork()
            pre_rev.issue({7: [Order(b, 'move', point=(14, 2))]})
            self.assertLess(_step_to_launch(pre_rev)['intended'][1], pre_rev.units[b].y)
            self.assertEqual(_finish(pre_rev)['result'], 'hit')

            pre_stop = base.fork()
            pre_stop.issue({7: [Order(b, 'idle')]})
            self.assertEqual(_step_to_launch(pre_stop)['intended'], pre_stop.units[b].pos)
            self.assertEqual(_fork_move(pre_stop, 7, b, (14, 25))[1]['result'], 'miss')
            self.assertEqual(_finish(pre_stop)['result'], 'hit')

    def test_lead_tech_live_research_and_slot_gate(self):
        for hz in (4, 10):
            for techs, expect_lead in (((), False), (('forging',), True)):
                w, _, b = _match(hz=hz, seed=0, cfg={'lead_tech': 'forging'}, atk=5, dfd=9,
                                 slots=[Slot(5, team=1, techs=techs), Slot(9, team=2)])
                launch = _step_to_launch(w)
                self.assertTrue(launch['accurate'])
                self.assertEqual(launch['intended'][1] > w.units[b].y, expect_lead)
                self.assertEqual(_finish(w)['result'], 'hit' if expect_lead else 'miss')

            # Live research mid-match enables lead on the same archer without editing internals.
            slots = [Slot(5, team=1, age=2, stock=(200, 0, 0, 0)), Slot(9, team=2, age=3), Slot(12, team=3)]
            w, a, b = _match(hz=hz, seed=2, cfg={'lead_tech': 'forging'}, atk=5, dfd=9, slots=slots)
            sm = w.spawn(5, 'smith', (4.5, 4.5))
            self.assertEqual(_step_to_launch(w)['intended'], w.units[b].pos)
            self.assertEqual(_finish(w)['result'], 'miss')

            w.issue({5: [Order(sm, 'research', item='forging'), Order(a, 'idle')],
                     9: [Order(b, 'move', point=(14, 11.2))]})
            while 'forging' not in w.observe(5).techs:
                w.step()
            w.issue({5: [Order(a, 'attack', w.contact_id(5, b))], 9: [Order(b, 'move', point=(14, 25))]})
            l2 = _step_to_launch(w, seen=len(_events(w, 'launch')))
            self.assertTrue(l2['accurate'] and l2['intended'][1] > w.units[b].y)
            self.assertEqual(_fork_move(w, 9, b, (14, 2))[1]['result'], 'miss')
            self.assertEqual(_finish(w)['result'], 'hit')

    def test_continuous_visibility_required_for_lead(self):
        data = Rules.load().export()
        data['types']['archer']['sight'] = 4.2
        short_sight = Rules.from_dict(data)
        kw = dict(cfg={'lead': True}, rules=short_sight,
                  slots=[Slot(3, team=1), Slot(7, team=2), Slot(11, team=1)],
                  extra={'relations': {'shared_vision': True}})

        for hz in (4, 10, 20):
            # Shared vision via ally scout: continuous sight leads; lost sight at launch leaks nothing.
            launch_tick = 1 + _world(hz=hz).ticks(0.35)
            scout_pos = (14.4, 11.4 + (launch_tick - 1) * 1.35 / hz - 8.95)
            w, _, b, scout = _match((14.4, 11.4), (14.4, 25), hz=hz, seed=0,
                                    scouts=((11, 'scout', scout_pos),), **kw)
            while w.tick < launch_tick - 1:
                w.step()
            self.assertTrue(_sees(w, 3, 7))
            old_pos = w.units[b].pos

            keep = w.fork()
            keep.issue({11: [Order(scout, 'move', point=(14.4, 20))]})
            self.assertGreater(_step_to_launch(keep)['intended'][1], keep.units[b].y)
            self.assertTrue(_sees(keep, 3, 7))
            self.assertEqual(_finish(keep)['result'], 'hit')

            lost_n, lost_e = w.fork(), w.fork()
            lost_n.issue({11: [Order(scout, 'move', point=(14.4, 1))]})
            lost_e.issue({11: [Order(scout, 'move', point=(14.4, 1))], 7: [Order(b, 'move', point=(25, 11.4))]})
            ln, le = _step_to_launch(lost_n), _step_to_launch(lost_e)
            self.assertFalse(_sees(lost_n, 3, 7) or _sees(lost_e, 3, 7))
            self.assertEqual((ln['intended'], le['intended'], ln['aim']), (old_pos, old_pos, le['aim']))

            # Sight break mid-windup cancels lock before normal launch tick.
            broken, _, _, sc2 = _match((14.4, 11.4), (14.4, 25), hz=hz, seed=0,
                                       scouts=((11, 'scout', (14.4, 2.55)),), **kw)
            broken.step()
            broken.step({11: [Order(sc2, 'move', point=(14.4, 0.5))]})
            self.assertFalse(_sees(broken, 3, 7))
            while broken.tick < launch_tick:
                broken.step()
            self.assertEqual(_events(broken, 'launch'), [])

        # Normal rules: target boarding a transport on launch tick drops sight/lead to last pos.
        coast = Grid(['.' * 15 + '~' * 15 for _ in range(20)])
        for hz in (4, 10):
            w, _, b = _match((14.5, 10.5), None, atk=2, dfd=6, origin=(10.5, 10.5),
                             hz=hz, seed=0, cfg={'lead': True}, grid=coast, slots=[Slot(2), Slot(6)])
            tr = w.spawn(6, 'transport', (15.5, 10.5))
            while w.tick < w.ticks(0.35):
                w.step()
            old_pos = w.units[b].pos
            w.issue({6: [Order(b, 'board', tr)]})
            self.assertEqual(_step_to_launch(w)['intended'], old_pos)
            self.assertEqual(_finish(w)['result'], 'miss')

    def test_accuracy_is_not_actual_hit_rate(self):
        for hz in (4, 10):
            acc = no_lead = lead_hit = rev_hit = acc_miss = miss_hit = 0
            for seed in range(60):
                w0, _, _ = _match(hz=hz, seed=seed, cfg={'lead': False})
                l0, r0 = _step_to_launch(w0), _finish(w0)['result'] == 'hit'
                acc, no_lead, acc_miss = acc + l0['accurate'], no_lead + r0, acc_miss + (l0['accurate'] and not r0)

                w1, _, b1 = _match(hz=hz, seed=seed, cfg={'lead': True})
                l1 = _step_to_launch(w1)
                rr, r1 = _fork_move(w1, 7, b1, (14, 2))[1]['result'] == 'hit', _finish(w1)['result'] == 'hit'
                lead_hit, rev_hit, miss_hit = lead_hit + r1, rev_hit + rr, miss_hit + (not l1['accurate'] and r1)
            self.assertTrue(acc_miss > 0 and miss_hit > 0 and no_lead < acc and rev_hit < acc and lead_hit > acc)

    def test_reproducibility_boundary_degradation_and_legacy_unchanged(self):
        for hz in (4, 10):
            runs = []
            for _ in range(2):
                w, _, b = _match(hz=hz, seed=7, cfg={'lead': True})
                _step_to_launch(w)
                c1, c2 = _fork_move(w, 7, b, (14, 2))[0], _fork_move(w, 7, b, (14, 2))[0]
                self.assertEqual((c1.checksum(), c1.events), (c2.checksum(), c2.events))
                runs.append((c1.checksum(), c1.events))
            self.assertEqual(runs[0], runs[1])

        # Boundary: faster-than-projectile target degrades lead() -> current pos; bad orders/config fail cleanly.
        fast = Rules.load().export()
        fast['types']['knight']['speed'] = 8.0
        w, _, b = _match((12, 12), None, hz=10, seed=0, cfg={'lead': True}, rules=Rules.from_dict(fast))
        while w.tick < w.ticks(0.35):
            w.step()
        w.issue({7: [Order(b, 'move', point=(35, 12))]})
        self.assertEqual(_step_to_launch(w)['intended'], w.units[b].pos)
        self.assertEqual(_finish(w)['result'], 'miss')
        self.assertEqual(w.issue({7: [Order(b, 'move', point=(-5, 12))]})[0][2], 'invalid_destination')
        with self.assertRaises(ValueError):
            _world(cfg={'lead_tech': 'missing_tech'})

        # Legacy engine (systems=None) keeps deterministic checksum, no launch/impact events or scatter stream.
        def run_legacy():
            lw = World(Grid.plain(40, 30), [Slot(3), Slot(7)], seed=0, hz=4)
            la, lb = lw.spawn(3, 'archer', (10, 12)), lw.spawn(7, 'knight', (14, 11.2))
            lw.issue({3: [Order(la, 'attack', lw.contact_id(3, lb))], 7: [Order(lb, 'move', point=(14, 25))]})
            [lw.step() for _ in range(12)]
            return lw

        l_a, l_b = run_legacy(), run_legacy()
        self.assertEqual((l_a.checksum(), _events(l_a, 'launch'), _events(l_a, 'impact')), (l_b.checksum(), [], []))
        self.assertFalse(any(k.startswith('scatter:') for k in l_a.streams))


if __name__ == '__main__':
    unittest.main()
