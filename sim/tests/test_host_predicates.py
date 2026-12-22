"""Compare pure condition decoding to unmodified interpreter scans."""
from copy import deepcopy
from unittest import TestCase

from sim.match import Match, setup
from sim.per.host_controller import for_match
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


class PredicateTests(TestCase):
    def paired(self, code, *, seats=2, **kwargs):
        cfg = Match(teams=(None,)*seats, limit_s=60)
        w, _ = setup(cfg, seed=11)
        p = script(code)
        return w, [for_match(p, cfg, seats, seed=11, batch_misses=flag, **kwargs)
                   for flag in (False, True)]

    def check(self, w, agents):
        rows = []
        for ai in agents:
            orders = ai(w.observe(len(w.players)))
            s = ai.state
            rows.append(deepcopy((orders, s.goals, s.strategic, s.counters, s.memory,
                                  s.approximations, s.trace.snapshot(), s.disabled,
                                  ai.steps, ai.fired, ai.blocked, s.random.getstate())))
        self.assertEqual(rows[0], rows[1])
        self.assertIsNone(agents[0].machine._predicates)
        self.assertIsNotNone(agents[1].machine._predicates)

    def test_constants_defaults_nested_and_side_effects(self):
        w, agents = self.paired("""
            (defconst mid 22)
            (defrule (goal mid -1) (not (false)) (true) (game-time < 1)
              (up-compare-goal mid s:< 200) => (set-goal mid my-player-number))
            (defrule (goal mid 3) (up-modify-goal 7 c:+ 1) (false) => (set-goal 2 0))
            (defrule (not (up-compare-goal 7 c:< 0)) (up-compare-sn 120 c:== 0)
              (or (goal mid 3) (goal 99999 3))
              (strategic-number sn-target-player == 0) => (set-goal 4 mid))
            (defrule (up-compare-goal mid g:> 7) (game-time g:>= 7)
              (up-compare-goal 4 == 22) => (set-goal 10 3) (disable-self))
            (defrule (goal 102 42) (up-compare-sn 700 == 0) => (set-goal 1 1))
            (defrule (not (true)) (goal 0 1) => (set-goal 9 9))
        """, seats=3)
        for _ in range(3):
            self.check(w, agents)
            w.advance(until=w.tick+w.hz)
        self.assertEqual(agents[1].goals, {22: 3, 7: 2, 4: 22, 10: 3})
        self.assertEqual(agents[1].state.counters["up-modify-goal"], 3)
        self.assertFalse(agents[1].state.approximations)

    def test_object_aliases_never_rewrite_numeric_operands_or_jumps(self):
        from sim.per.host_catalog import CONSTANTS

        self.assertFalse([k for k in CONSTANTS if k.lstrip("+-").isdecimal()])
        code = """
            (defconst destination 904)
            (defrule (true) => (set-goal 83 0) (set-goal 904 904)
               (set-goal 100 villager-class) (set-goal 101 villager)
               (up-jump-direct c: destination))
        """ + "(defrule (true) => (set-goal 83 999))\n"*903 + """
            (defrule (goal 904 904) (goal 100 904) (goal 101 83)
              (up-compare-goal 83 c:== 0) =>
              (up-get-rule-id 88) (up-full-reset-search)
              (up-find-local c: 904 c: 20) (up-get-search-state 110))
        """
        for injected in ({}, {"904": 83, "83": 70}):
            with self.subTest(injected=injected):
                w, agents = self.paired(code, constants=injected)
                self.check(w, agents)
                self.assertEqual(agents[1].fired, (0, 904))
                self.assertEqual(agents[1].goals[88], 904)
                self.assertEqual(agents[1].goals[110], 3)
                self.assertEqual(agents[1].goals[83], 0)

    def test_numeric_constant_names_do_not_shadow_rule_addresses(self):
        for token in ("904", "+904", "-904"):
            with self.subTest(token=token), self.assertRaisesRegex(ScriptError, "invalid constant"):
                script(f"(defconst {token} 83) (defrule (true) => (do-nothing))")

    def test_binding_changes_and_transaction_copies(self):
        w, agents = self.paired("""
            (defrule (true) => (set-goal 2 8))
            (defrule (goal 2 dynamic) => (up-modify-goal 5 c:+ 1))
        """, constants={"dynamic": 8})
        self.check(w, agents)
        original = agents[1]
        agents = deepcopy(agents)
        for ai in agents:
            ai.constants["dynamic"] = 15
        w.advance(until=w.hz)
        self.check(w, agents)
        self.assertEqual(agents[1].goals[5], 0)
        original(w.observe(2))
        self.assertEqual(original.goals[5], 1)

    def test_tables_recheck_writes_duplicates_partial_scans_and_disabled(self):
        code = """
          (defrule (true) => (set-goal 1 2))
          (defrule (goal 1 1) => (set-goal 8 1))
          (defrule (goal 1 2) => (set-goal 1 4))
          (defrule (goal 1 3) => (set-goal 8 3))
          (defrule (goal 1 4) => (up-modify-goal 7 c:+ 1))
          (defrule (goal 1 4) => (up-modify-goal 7 c:+ 1))
          (defrule (goal 1 5) => (set-goal 8 5))
          (defrule (goal 1 6) => (set-goal 8 6))
        """
        for disabled in (False, True):
            w, agents = self.paired(code)
            if disabled:
                for ai in agents:
                    ai.state.disabled.add(5)
            self.check(w, agents)
            self.assertTrue(agents[1].machine._predicates[2])
            self.assertEqual(agents[1].goals, {1: 4, 7: 0 if disabled else 1})
            self.assertEqual(agents[1].state.counters["goal"], 6 if disabled else 7)
            self.assertEqual(agents[1].steps, 8)
        w, agents = self.paired(code, budget=7)
        for ai in agents:
            with self.assertRaisesRegex(ScriptError, "#7: PER scan budget exceeded"):
                ai(w.observe(2))
            self.assertFalse(ai.goals)

    def test_unknown_or_invalid_operands_raise_only_if_reached(self):
        for row in ("(goal 0 1)", "(up-compare-goal 1 c:! 3)", "(goal 2 missing)",
                    "(up-compare-sn focus-player == 1)", "(goal 10 123-text)"):
            w, agents = self.paired("(defrule (game-time >= 1) "+row+" => (set-goal 6 3))")
            self.check(w, agents)
            w.advance(until=w.hz)
            errors = []
            for ai in agents:
                with self.assertRaises(ScriptError) as caught:
                    ai(w.observe(2))
                errors.append(str(caught.exception))
                self.assertEqual(ai.state.ms, 0)
            self.assertEqual(errors[0], errors[1])
