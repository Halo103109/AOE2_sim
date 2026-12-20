"""Standalone parser and register tests with no dependency on the root project."""
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from sim import Grid, Rules, Slot, World
from sim.per import Controller, ScriptError, Seat, bind, load, parse


class LanguageTests(unittest.TestCase):
    def setUp(self):
        self.grid = Grid.plain(30, 20)
        self.world = World(self.grid, [Slot(7, 2), Slot(22, 8)], hz=4)
        self.actor = self.world.spawn(7, "scout", (5, 7))
        self.starts = {7: (5, 7), 22: (25, 7)}
        self.seat = Seat(7, self.grid.rows, self.starts, numbers={1: 7, 2: 22})

    def test_utf8_bom_aliases_comments_quotes_and_file_loading(self):
        source = '''; standalone
        (defconst slot 1) (defconst copy slot)
        (defrule (player-number copy) =>
         (set-goal 88 -7) (chat-to-player 2 "hi; (train fake)")) ; safe
        '''
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.per"
            path.write_text(source, encoding="utf-8-sig")
            program = load(path)
        self.assertEqual(len(program.rules), 1)
        self.assertNotIn("train", program.operations)
        with self.assertRaisesRegex(ScriptError, "allow_partial"):
            Controller(program, self.seat)
        ai = Controller(program, self.seat, allow_partial=True)
        self.assertEqual(ai(self.world.observe(7)), ())
        self.assertEqual(ai.goals[88], -7)
        self.assertEqual(ai.outbox, (("chat-to-player", 2, "hi; (train fake)"),))

    def test_unsupported_syntax_is_rejected_even_in_dead_rules(self):
        for malformed in (
            "", "(load \"ignored\")", "(include \"other.xs\")", "#load-if-defined A",
            "(defrule (true) => )", "(defrule (true) => (set-goal 1 9)",
            "(defrule (false) => (up-jump-direct c: 0))",
            "(defrule (false) => (up-modify-goal 1 g:* 2))",
            "(defrule (up-compare-goal 1 g:>= 0) => (disable-self))",
            "(defrule (false) => (up-get-search-state 15998))",
            "(defrule (or (true)) => (train villager))",
            "(defrule (true) => (up-find-remote g: 41 c: 1))",
            "(defrule (true) => (up-target-point 41 2 8 0))",
            "(defrule (true) => (up-target-objects 1 action-gather -1 -1))",
            "(defrule (true) => (chat-to-player 2 \"open))",
            "(defrule (true) => (set-goal 1 2147483648))",
            "(defrule (true) => (up-get-fact 111 0 3))",
            "(defconst v 7)(defconst v 7)(defrule (true) => (do-nothing))",
            "(" * 65 + ")" * 65,
        ):
            with self.subTest(malformed=malformed), self.assertRaises(ScriptError):
                parse(malformed)

    def test_symbols_are_typed_and_unavailable_items_never_execute(self):
        for row in ("(build knight)", "(can-move)", "(research house)", "(train bogus)",
                    "(up-find-local c: ri-forging c: 3)"):
            with self.subTest(row=row), self.assertRaises(ScriptError):
                Controller(parse("(defrule (true) => " + row + ")"), self.seat, allow_partial=True)
        p = parse("(defrule (true) => (research ri-loom) (train monk))")
        mapping, coverage = bind(p, self.world.rules)
        self.assertEqual(mapping["ri-loom"], "loom")
        self.assertEqual(coverage.missing_objects, ("loom", "monk"))
        with self.assertRaises(ScriptError):
            Controller(p, self.seat)
        c = Controller(p, self.seat, allow_partial=True)
        self.assertFalse(c(self.world.observe(7)))
        self.assertEqual({key for _, key, _ in c.blocked}, {"loom", "monk"})

    def test_order_disable_persistence_and_timers_follow_game_seconds(self):
        p = parse("""
            (defrule (true) => (set-goal 7 2) (enable-timer 3 2) (disable-self))
            (defrule (not (false)) => (up-modify-goal 7 c:+ 3) (up-get-fact 0 0 11))
            (defrule (and (game-time >= 2) (timer-triggered 3)) =>
                 (up-modify-goal 15 g:= 7) (disable-timer 3))
            (defrule (or (goal 15 8) (goal 7 -1)) =>
                 (set-strategic-number sn-target-player-number 2)
                 (up-modify-goal 16 s:= sn-target-player-number))
            (defrule (strategic-number sn-target-player-number g:== 16) (goal 15 8)
              => (up-modify-sn sn-target-player-number c:- 1))
        """)
        ai = Controller(p, self.seat)
        first = self.world.observe(7)
        self.assertFalse(ai(first))
        self.assertFalse(ai(first))
        self.assertEqual(ai.goals, {7: 5, 11: 0})
        self.assertEqual(ai.disabled, {1})
        self.world.advance(until=2)
        ai(self.world.observe(7))
        self.assertEqual(ai.goals, {7: 8, 11: 2, 15: 8, 16: 2})
        self.assertEqual(ai.strategic["sn-target-player-number"], 1)
        self.assertNotIn(3, ai.timers)
        self.assertEqual(ai.fired, (2, 3, 4, 5))
        with self.assertRaises(ValueError):
            ai(first)
        ai.reset()
        ai(first)
        self.assertEqual(ai.goals[7], 5)

    def test_overflow_aborts_the_entire_pass(self):
        ai = Controller(parse("""
          (defrule (true) => (set-goal 7 2147483647) (disable-self))
          (defrule (goal 7 2147483647) => (up-modify-goal 7 c:+ 1))"""), self.seat)
        with self.assertRaises(OverflowError):
            ai(self.world.observe(7))
        self.assertEqual(ai.goals, {})
        self.assertFalse(ai.disabled)
        self.assertIsNone(ai.last_view)

    def test_missing_inputs_are_reported_and_not_invented(self):
        p = parse("""
          (defrule (taunt-detected 2 7) => (set-goal 5 1))
          (defrule (players-tribute-memory 2 food >= 1) => (set-goal 6 1))
          (defrule (true) =>
             (set-strategic-number sn-enable-boar-hunting 1)
             (up-get-threat-data 8 9 10 11)
             (up-find-player-flare 2 14)
             (up-log-data 0 "value=%d" g: 8))
        """)
        ai = Controller(p, self.seat, allow_partial=True)
        ai(self.world.observe(7))
        self.assertNotIn(5, ai.goals)
        self.assertNotIn(6, ai.goals)
        self.assertEqual([ai.goals[i] for i in (8, 9, 10, 11, 14, 15)], [-1] * 6)
        self.assertEqual(ai.coverage.stored_only, ("sn-enable-boar-hunting",))
        self.assertIn("taunt-detected", ai.coverage.missing_events)
        self.assertEqual(ai.outbox, (("up-log-data", "value=%d", -1),))

    def test_no_cross_seat_or_same_tick_double_scan(self):
        ai = Controller(parse("(defrule (true) => (do-nothing))"), self.seat)
        with self.assertRaises(TypeError):
            ai(self.world)
        with self.assertRaises(ValueError):
            ai(self.world.observe(22))
        v = self.world.observe(7)
        ai(v)
        with self.assertRaises(ValueError):
            ai(replace(v, stock=(5, 6, 7, 8)))

    def test_immutable_role_bindings_and_civilization_names(self):
        program = parse("(defrule (civ-selected frankish) (unit-type-count cavalry-test == 1) => (set-goal 1 2))")
        aliases = {"cavalry-test": "scout"}
        seat = Seat(7, self.grid.rows, self.starts, civ="franks")
        ai = Controller(program, seat, aliases=aliases, civilizations={"frankish": "franks"})
        aliases["cavalry-test"] = "knight"
        self.starts[7] = (0, 0)
        self.assertEqual(seat.home, (5, 7))
        ai(self.world.observe(7))
        self.assertEqual(ai.goals, {1: 2})
        with self.assertRaises(ScriptError):
            bind(program, Rules.load(), {"cavalry-test": "unavailable"})
