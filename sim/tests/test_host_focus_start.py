"""A zero focus can start an enumeration without adding a seat to the world."""
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.match import Match, openings, setup
from sim.native.ai import use_native_ai
from sim.per import Seat
from sim.per.host_controller import HostController, for_match
from sim.per.host_restart import machine_digest
from sim.per.host_snapshot import named_content
from sim.per.language import ScriptError
from sim.session import ReplayError
from sim.studio.branch import bindings, freeze, restore
from sim.tests import test_studio_branch as studio
from sim.tests.test_host_vm import script
from sim.tests.test_native_ai import LIBRARY, needs_library


KEY = "script_focus_zero_valid"
TAG = "player:focus-zero-valid"
WALK = """
(defrule (true) => (set-strategic-number 251 0) (set-goal 70 0))
(defrule (not (player-valid -206)) => (up-jump-direct c: 5))
(defrule (true) => (up-modify-sn 251 c:+ 1))
(defrule (player-in-game -206) => (up-modify-goal 70 c:+ 1))
(defrule (up-compare-sn 251 c:< 8) => (up-jump-direct c: 1))
(defrule (true) => (set-goal 71 1))
"""


class FocusStart(TestCase):
    def setUp(self):
        self.config = Match(limit_s=60)
        self.world, _ = setup(self.config, seed=11)
        self.view = self.world.observe(1)

    def policy(self, text=WALK, enabled=True, *, allowed=True, omit=False, fast=True):
        book = openings()
        if not omit:
            book[KEY] = enabled
        return for_match(script(text), self.config, 1, book=book, seed=11,
                         allow_approximate=allowed, batch_misses=fast)

    def test_walk_only_visits_the_two_real_seats(self):
        for fast in (False, True):
            ai = self.policy(fast=fast)
            self.assertEqual(ai(self.view), ())
            self.assertEqual(ai.goals[70], 2)
            self.assertEqual(ai.goals[71], 1)
            self.assertEqual(ai.state.strategic[251], 3)
            self.assertEqual(ai.approximation_counts, {TAG: 1})
            self.assertEqual(ai.state.counters["player-valid"], 4)
            self.assertEqual(ai.state.counters["player-in-game"], 3)
            self.assertEqual(ai(self.view), ())
            self.assertEqual(ai.state.counters["player-valid"], 4)
            self.assertEqual(self.world.observe(1), self.view)

    def test_validity_does_not_expose_or_create_a_player(self):
        ai = self.policy("""
            (defrule (true) => (set-strategic-number 251 0) (set-strategic-number 249 0))
            (defrule (player-valid focus-player) => (set-goal 50 1))
            (defrule (player-valid 0) => (set-goal 51 1))
            (defrule (player-valid target-player) => (set-goal 52 1))
            (defrule (player-in-game focus-player) => (set-goal 53 1))
            (defrule (player-resigned focus-player) => (set-goal 54 1))
            (defrule (player-computer focus-player) => (set-goal 55 1))
            (defrule (stance-toward focus-player enemy) => (set-goal 56 1))
            (defrule (player-human focus-player) => (set-goal 57 1))
            (defrule (players-stance focus-player ally) => (set-goal 58 1))
            (defrule (true) => (set-strategic-number 251 -1))
            (defrule (player-valid focus-player) => (set-goal 59 1))
            (defrule (true) => (set-strategic-number 251 4))
            (defrule (player-valid focus-player) => (set-goal 60 1))
            (defrule (true) => (set-strategic-number 251 2))
            (defrule (player-valid focus-player) => (set-goal 61 1))
        """)
        self.assertEqual(ai(self.view), ())
        self.assertEqual(dict(ai.goals), {50: 1, 61: 1})
        self.assertEqual(ai.approximation_counts, {TAG: 1})

    def test_default_and_off_are_unchanged_and_binding_is_explicit(self):
        default, off, on = self.policy(omit=True), self.policy(enabled=False), self.policy()
        for ai in (default, off):
            ai(self.view)
            self.assertEqual(ai.goals[70], 0)
            self.assertEqual(ai.goals[71], 1)
            self.assertNotIn(TAG, ai.approximation_counts)
        self.assertEqual(machine_digest(default), machine_digest(off))
        self.assertEqual(named_content(default), named_content(off))
        self.assertEqual((*named_content(off), KEY), named_content(on))
        for bad in (1, 0, None, "true", []):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, KEY):
                self.policy(enabled=bad)

    def test_strict_rejects_only_a_changed_fact_and_rolls_back(self):
        ai = self.policy(allowed=False)
        before = machine_digest(ai)
        with self.assertRaisesRegex(ScriptError, TAG):
            ai(self.view)
        self.assertEqual(machine_digest(ai), before)
        self.assertIsNone(ai.last_view)
        self.assertNotIn(TAG, ai.state.approximations)
        unchanged = self.policy("""
            (defrule (true) => (set-strategic-number 251 1))
            (defrule (player-valid -206) => (set-goal 9 2))
        """, allowed=False)
        unchanged(self.view)
        self.assertEqual(unchanged.goals[9], 2)
        self.assertFalse(unchanged.approximation_counts)

    def test_enumeration_enables_real_orders_only_against_a_visible_opponent(self):
        program = script("""
            (defrule (true) => (set-strategic-number 251 0))
            (defrule (player-valid focus-player) =>
                (up-modify-sn 251 c:+ 2)
                (up-full-reset-search)
                (up-find-local c: 4 c: 1)
                (up-find-remote c: villager c: 1)
                (up-target-objects 0 0 -1 -1))
        """)
        for enabled in (False, True):
            for visible in (False, True):
                with self.subTest(enabled=enabled, visible=visible):
                    w = World(Grid.plain(32, 20), [Slot(1), Slot(2)], hz=2)
                    archer = w.spawn(1, "archer", (4.5, 6.5))
                    enemy = w.spawn(2, "villager", (7.5 if visible else 27.5, 6.5))
                    seat = Seat(1, w.grid.rows, {1: (4, 6), 2: (27, 6)})
                    bot = HostController(program, seat, rules=w.rules, book={**openings(), KEY: enabled},
                                         allow_approximate=True)
                    view = w.observe(1)
                    orders = bot(view)
                    self.assertEqual(w.observe(1), view)
                    self.assertEqual(bot.approximation_counts.get(TAG, 0), int(enabled))
                    expected = (Order(archer, "attack", w.contact_id(1, enemy)),) if visible and enabled else ()
                    self.assertEqual(orders, expected)
                    self.assertTrue(all(not row[2] for row in w.issue({1: orders})))
                    for _ in range(8):
                        w.step()
                    self.assertEqual(w.counts["fire"] > 0, enabled and visible)
                    hits = [e for e in w.events if e["event"] == "damage" and e["damage"] > 0]
                    self.assertEqual({(e["actor"], e["target"]) for e in hits},
                                     {(archer, enemy)} if enabled and visible else set())

    @needs_library
    def test_native_and_python_share_the_same_explicit_query(self):
        py, rust = self.policy(), self.policy()
        py(self.view)
        with use_native_ai(LIBRARY, minimum=1):
            rust(self.view)
        self.assertEqual(rust.goals[70], 2)
        self.assertEqual(machine_digest(py), machine_digest(rust))
        self.assertEqual(rust.approximation_counts, {TAG: 1})


class FocusBranch(studio.Case):
    def test_rejects_changed_seat_before_replacing_the_new_battle(self):
        for seat in (1, 2):
            for source_on in (False, True):
                with self.subTest(seat=seat, source_on=source_on):
                    a, b = self.fresh(studio.SCRIPTED), self.fresh(studio.SCRIPTED)
                    changed = a if source_on else b
                    changed.s.controllers[seat].support.book[KEY] = True
                    self.assertNotIn(KEY, self.profiles["match"].options)
                    x, y = bindings(a)["scripts"], bindings(b)["scripts"]
                    self.assertNotEqual(x[str(seat)], y[str(seat)])
                    self.assertEqual(x[str(3-seat)], y[str(3-seat)])
                    a.advance(2)
                    self.assertFalse(a.error)
                    before = freeze(b)
                    with self.assertRaisesRegex(ReplayError, "PER"):
                        restore(freeze(a), b)
                    self.assertEqual(freeze(b), before)
