"""Batch only repeated ID misses whose scanned state is provably affine."""
from unittest import TestCase

from sim.match import Match, setup
from sim.per.host_controller import for_match
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script

STEP = """
(defrule (true) => (set-goal 10 {start}) (set-goal 20 0) (set-goal 30 0))
(defrule (up-compare-goal 10 {op} {stop}) => (up-jump-direct c: 6))
(defrule (up-set-target-by-id g: 10) => (up-get-object-data 0 30) (up-modify-goal 20 c:+ 1))
(defrule (goal 10 407) => (set-goal 40 99))
(defrule (true) => (up-modify-goal 10 c:{inc} 1))
(defrule (true) => (up-jump-rule -5))
(defrule (true) => (up-get-object-data 0 31))
"""


class BatchTests(TestCase):
    def test_guarded_scan_read_only_facts_and_stable_marker(self):
        text = """
        (defrule (true) => (set-goal 1 6500) (set-goal 4 99))
        (defrule (current-age < castle-age) (unit-type-count villager > 0)
                 (up-set-target-by-id g: 1) => (set-goal 4 123))
        (defrule (true) => (set-goal 4 -1))
        (defrule (goal 4 123) => (set-goal 5 45))
        (defrule (current-age < castle-age) (unit-type-count villager > 0)
                 (up-compare-goal 1 < 7400) (can-afford-building house)
              => (up-modify-goal 1 c:+ 1) (up-jump-rule -4))
        """
        fast = self.run_both(text)
        self.assertGreater(fast[0], 3400)
        self.assertEqual(fast[2], {1: 7400, 4: -1})
        # A goal-dependent condition can turn false even without any new
        # objects entering the otherwise empty interval.
        changing = text.replace("current-age < castle-age", "current-age g:< 1")
        self.assertEqual(self.run_both(changing)[0], 0)
        modified = text.replace("(set-goal 4 -1)", "(set-goal 4 -1) (up-modify-goal 4 c:+ 1)")
        self.assertEqual(self.run_both(modified)[0], 0)

    def run_both(self, code, **kw):
        p = script(code)
        cfg = Match(limit_s=60)
        w, _ = setup(cfg, seed=11)
        results = []
        for fast in (False, True):
            ai = for_match(p, cfg, 1, seed=11, batch_misses=fast, **kw)
            ai(w.observe(1))
            results.append((ai.batched, ai.steps, ai.goals, ai.strategic, ai.fired,
                            ai.state.counters, ai.state.trace.snapshot(), ai.orders,
                            ai.state.memory, ai.state.random.getstate()))
        self.assertEqual(results[0][1:], results[1][1:])
        return results[1]

    def test_both_directions_stop_at_live_objects_and_exact_test(self):
        for start, stop, op, inc in ((1, 1800, "c:>", "+"), (1800, 1, "c:<", "-")):
            with self.subTest(inc=inc):
                code = STEP.format(start=start, stop=stop, op=op, inc=inc)
                result = self.run_both(code)
                self.assertGreater(result[0], 8000)
                self.assertGreater(result[2][20], 0)
                self.assertEqual(result[2][30], result[2][31])
                self.assertEqual(result[2][40], 99)

    def test_probe_reports_are_equivalent(self):
        from sim.per.host_probe import probe
        p = script(STEP.format(start=1, stop=1800, op="c:>", inc="+"))
        fast = probe(p, seed=11, seconds=1)
        self.assertTrue(fast["ok"])
        self.assertEqual(fast, probe(p, seed=11, seconds=1, batch_misses=False))

    def test_counter_as_a_fact(self):
        code = """
          (defrule (true) => (set-goal 50 2000) (set-strategic-number 16 100))
          (defrule (up-compare-goal 50 s:< 16) => (up-jump-direct c: 4))
          (defrule (up-set-target-by-id g: 50) => (do-nothing))
          (defrule (up-modify-goal 50 c:- 1) => (up-jump-direct c: 1))
          (defrule (true) => (do-nothing))"""
        batched, _, goals, *_ = self.run_both(code)
        self.assertGreater(batched, 5000)
        self.assertEqual(goals, {50: 99})

    def test_constant_point_guard_and_fall_back_on_coordinate_writes(self):
        code = """
          (defrule (true) => (set-goal 10 4000) (set-goal 12 -1) (set-goal 13 -1))
          (defrule (up-set-target-by-id g: 10) => (set-goal 40 1))
          (defrule (up-point-explored 12 != 0) (up-set-target-by-id g: 10) => (set-goal 41 1))
          (defrule (up-compare-goal 10 < 4400) (game-time < 60)
              => (up-modify-goal 10 c:+ 1) (up-jump-rule -3))
          (defrule (true) => (do-nothing))"""
        self.assertGreater(self.run_both(code)[0], 1000)
        changed = code.replace("(up-jump-rule", "(up-modify-goal 13 c:+ 1) (up-jump-rule")
        self.assertEqual(self.run_both(changed)[0], 0)

    def test_probe_returns_to_earlier_rule_and_discards_partial_scan(self):
        from sim.per.host_vm import Machine
        m = Machine(script("""
          (defrule (true) => (set-goal 11 3))
          (defrule (true) => (set-goal 10 5))
          (defrule (goal 20 1) => (up-jump-direct c: 0))"""))
        with self.assertRaisesRegex(ScriptError, "missing return"):
            m.scan(0, pc=1, until=0)
        self.assertEqual(m.state.goals, {})
        m.state.goals[20] = 1
        result = m.scan(0, pc=1, until=0)
        self.assertEqual(result.fired, [1, 2])
        self.assertEqual(m.state.goals, {10: 5, 20: 1})
        for dest in (1, 3, False, -1):
            with self.assertRaisesRegex(ScriptError, "invalid probe"):
                m.scan(1, pc=1, until=dest)

    def test_moving_guard_and_detailed_trace(self):
        text = """
          (defrule (true) => (set-goal 10 1000) (set-goal 11 1400))
          (defrule (true) => (up-modify-goal 11 c:- 3))
          (defrule (up-set-target-by-id g: 10) => (set-goal 20 1))
          (defrule (up-compare-goal 10 g:< 11) (game-time < 5)
             => (up-modify-goal 10 c:+ 1) (up-jump-rule -3))
          (defrule (true) => (do-nothing))"""
        self.assertGreater(self.run_both(text)[0], 200)
        self.assertEqual(self.run_both(text, detail=True)[0], 0)

    def test_never_skips_side_effects_and_never_loses_budget_errors(self):
        text = STEP.format(start=1, stop=1100, op="c:>", inc="+")
        self.assertEqual(self.run_both(text.replace("(up-jump-rule", "(generate-random-number 10) (up-jump-rule"))[0], 0)
        p = script(text)
        cfg = Match(limit_s=60)
        w, _ = setup(cfg, seed=11)
        failures = []
        for fast in (False, True):
            ai = for_match(p, cfg, 1, seed=11, batch_misses=fast, budget=764)
            with self.assertRaises(ScriptError) as ex:
                ai(w.observe(1))
            failures.append(str(ex.exception))
            self.assertFalse(ai.goals)
        self.assertEqual(failures[0], failures[1])
