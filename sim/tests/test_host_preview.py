"""Sensitivity checks on copies must never leak synthetic observations into play."""
from dataclasses import replace
from unittest import TestCase

from sim.match import Match
from sim.model import Contact
from sim.per.host_match import ScriptMatch
from sim.per.language import ScriptError
from sim.tests.test_host_match import branching, local, simple


def scenario():
    return local("""
    (defrule (true) =>
      (set-strategic-number sn-focus-player-number 2)
      (up-full-reset-search) (up-find-remote c: skirmisher-line c: 15)
      (up-get-search-state 11))
    (defrule (goal 13 3) => (train villager))
    """)


def fake(i, tick):
    return Contact(81000+i, 2, "skirmisher", (8.5+i, 10.5), 30, tick, True)


class PreviewTests(TestCase):
    def match(self, pkg):
        return ScriptMatch(Match(teams=(None, None)), {1: pkg, 2: simple()})

    def test_preview_only_changes_the_requested_observation(self):
        m = self.match(scenario())
        m.step()
        control = m.fork()
        baseline = m.report()
        tick = m.turn.tick
        query = dict(goals=(13,), strategic=(251,), rules=(1,))
        for n, age in ((3, 0), (3, 1), (2, 0), (0, 0)):
            contacts = [fake(i, tick-age) for i in range(n)]
            response = m.preview_scan(1, extra_contacts=contacts, **query)
            observed = n if age == 0 else 0
            self.assertTrue(response["isolated"])
            self.assertFalse(response["committed"])
            self.assertEqual((response["extra_visible"], response["extra_memory"]), (observed, n-observed))
            self.assertEqual(response["scan"]["goals"][13], observed)
            self.assertEqual(response["scan"]["hits"][1], int(observed == 3))
            self.assertEqual([o.verb for o in response["orders"]], ["train"] if observed == 3 else [])
            self.assertEqual(m.report(), baseline)
        response["scan"]["goals"][13] = 99
        m.step()
        control.step()
        self.assertEqual(m.report(), control.report())
        self.assertEqual(m.scan_summary(1, **query)["goals"][13], 0)

    def test_xs_state_and_rng_are_not_advanced_and_control_agrees(self):
        m = self.match(branching())
        for _ in range(3):
            q = dict(goals=(50, 51), rules=(0, 1, 2))
            before = m.report()
            a = m.preview_scan(1, **q)
            self.assertEqual(m.preview_scan(1, **q), a)
            self.assertEqual(m.report(), before)
            m.step(ticks=1)
            self.assertEqual(a["orders"], m.frame(1).orders)
            self.assertEqual(a["scan"], m.scan_summary(1, **q))
            with self.assertRaisesRegex(ValueError, "scheduled"):
                m.preview_scan(1)
            m.step(ticks=1)

    def test_deferred_probe_keeps_its_pre_tick_view_after_real_steps(self):
        m = self.match(branching())
        q = dict(goals=(50, 51), rules=(0, 1, 2))
        captured = m.scan_probe(1)
        m.step()
        expected = m.scan_summary(1, **q)
        m.step()
        self.assertNotEqual(m.scan_summary(1, **q)["goals"], expected["goals"])
        self.assertEqual(captured(**q)["scan"], expected)
        with self.assertRaises(ValueError):
            captured(extra_contacts=(fake(1, 1),))

    def test_invalid_inputs_cannot_change_the_current_frame(self):
        m = self.match(scenario())
        before = m.report()
        c = fake(1, 0)
        for batch in ([c, c], [replace(c, owner=1)], [replace(c, owner=3)],
                      [replace(c, tick=1)], [replace(c, pos=(0, -1))],
                      [replace(c, kind="absent")], [replace(c, hp=0)], [object()]):
            with self.assertRaises(ValueError):
                m.preview_scan(1, extra_contacts=batch)
        for seat in (0, True, 3):
            with self.assertRaises(ValueError):
                m.preview_scan(seat)
        self.assertEqual(m.report(), before)
        m = self.match(local("(defrule (true) => (unsupported-op))"))
        before = m.report()
        with self.assertRaises(ScriptError):
            m.preview_scan(1)
        self.assertEqual(m.report(), before)
