"""Cross-check hosted scan shortcuts against scalar evaluation on small public scripts."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from sim.match import Match, setup
from sim.native.ai import use_native_ai
from sim.per import host_vm
from sim.per.host_controller import for_match
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script
from sim.tests.test_native_ai import LIBRARY, needs_library, state


def walk(early):
    # The skipped middle of the walk may contain actual hits, including a
    # target whose handle is the lower bound when the increment comes first.
    delta = "(up-modify-goal 50 c:- 1)"
    return f"""
        (defrule (true) => (set-goal 50 500) (set-strategic-number 16 0))
        (defrule (up-compare-goal 50 s:<= 16) => (up-jump-direct c: 5))
        (defrule {delta if early else ""} (not (up-set-target-by-id g: 50)) =>
            (up-jump-direct c: {1 if early else 4}))
        (defrule (true) => (up-get-object-data 0 32) (up-modify-goal 31 c:+ 1))
        (defrule {"(true)" if early else delta} => (up-jump-direct c: 1))
        (defrule (true) => (do-nothing))
    """


class ThroughputTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = Match(limit_s=60)
        world, _ = setup(cls.cfg, seed=11)
        cls.views = [world.observe(1)]
        for _ in range(2):
            world.advance(until=world.tick+world.hz)
            cls.views.append(world.observe(1))

    def agent(self, code, fast=True, **kwargs):
        return for_match(script(code), self.cfg, 1, seed=11, batch_misses=fast,
                         allow_approximate=True, **kwargs)

    def evaluate(self, ai, view):
        try:
            orders = ai(view)
        except ScriptError as exc:
            return str(exc), exc.kind, exc.reason, exc.rule, exc.operation, exc.xs_calls, state(ai.machine)
        return (orders, ai.steps, ai.fired, ai.batched, ai.xs_calls, ai.blocked,
                ai.approximation_counts, ai.first_approximation, state(ai.machine))

    def pair(self, code, *, scans=1, **options):
        plain, fast = [self.agent(code, value, **options) for value in (False, True)]
        for view in self.views[:scans]:
            expected = self.evaluate(plain, view)
            self.assertEqual(self.evaluate(fast, view), expected)
        return fast, expected

    def test_walk_with_hits_both_increment_positions_and_both_directions(self):
        original = host_vm.run_probes
        laps = []

        def watch(*args):
            result = original(*args)
            laps.append(result[0])
            return result

        for early in (True, False):
            descending = walk(early)
            ascending = descending.replace("50 500", "50 0").replace("16 0", "16 500").replace(
                "s:<=", "s:>=").replace("c:-", "c:+")
            for code in (ascending, descending):
                with self.subTest(early=early, ascending=code == ascending):
                    laps.clear()
                    with patch.object(host_vm, "run_probes", watch):
                        ai, _ = self.pair(code, scans=2)
                    self.assertGreater(sum(laps), 0)
                    self.assertGreater(ai.goals[31], 0)
                    self.assertEqual(ai.state.counters["up-set-target-by-id"], 1000)
                    self.assertEqual(ai.batched, 0)

    def test_budget_exhaustion_at_every_offset_rolls_back(self):
        for early in (True, False):
            for budget in range(35, 39):
                with self.subTest(early=early, budget=budget):
                    ai, result = self.pair(walk(early), budget=budget)
                    self.assertEqual(result[1], "budget")
                    self.assertFalse(ai.goals)
                    self.assertFalse(ai.state.counters)
                    self.assertEqual(ai.state.passes, 0)

    def test_walk_wraps_and_stops_on_guard(self):
        code = walk(True).replace("50 500", "50 -2147483642").replace(
            "s:<=", "c:>=").replace("c:>= 16", "c:>= 0")
        ai, _ = self.pair(code, budget=32)
        self.assertEqual(ai.goals[50], 2147483647)
        self.assertEqual(ai.state.counters["up-set-target-by-id"], 7)

    def test_no_specialization_with_detail_or_an_extra_side_effect(self):
        with patch.object(host_vm, "run_probes", side_effect=AssertionError):
            ai, _ = self.pair(walk(True), detail=True)
            self.assertEqual(ai.goals[50], 0)
            ai, _ = self.pair(walk(False).replace(
                "(up-jump-direct c: 4)", "(up-modify-goal 34 c:+ 1) (up-jump-direct c: 4)"))
            self.assertGreater(ai.goals[34], 0)

    def test_warmed_literals_keep_diagnostics_and_isolate_forks(self):
        code = """
            (defrule (true) => (set-goal 1 2147483647) (set-goal 2 1)
                (up-modify-goal 1 g:+ 2) (up-modify-goal 1 c:- 3-note)
                (up-modify-goal 4 c:+ 1) (up-modify-goal 4 g:* 2))
        """
        ai, _ = self.pair(code, scans=2)
        self.assertEqual(ai.goals[1], 2147483645)
        self.assertEqual(ai.approximation_counts["number:numeric-prefix"], 1)
        other = deepcopy(ai)
        old = state(ai.machine)
        other(self.views[2])
        self.assertEqual(state(ai.machine), old)
        self.assertEqual(other.goals[4], ai.goals[4]+1)
        self.assertIsNot(ai.state.memory["handles"], other.state.memory["handles"])
        self.assertIsNot(ai.state.random, other.state.random)

    def test_cursor_limits_reset_filters_and_live_group_flags(self):
        code = """
            (defrule (true) =>
                (up-full-reset-search)
                (up-find-local c: villager c: 1) (up-find-local c: villager c: 1)
                (up-get-search-state 10) (up-remove-objects 1 -1 c:>= 1)
                (up-get-search-state 20) (up-create-group 0 0 c: 3)
                (up-modify-group-flag 1 c: 3) (set-goal 8 3)
                (up-remove-objects 1 73 g:== 8) (up-get-search-state 30)
                (up-full-reset-search) (fe-filter-garrisoned c: 2)
                (up-find-local c: villager c: 10) (up-get-search-state 40))
        """
        reference = self.agent(code, fast=False)
        expected = [self.evaluate(reference, view) for view in self.views]
        ai = self.agent(code)
        for view, row in zip(self.views, expected):
            self.assertEqual(self.evaluate(ai, view), row)
            self.assertEqual([ai.goals[i] for i in (10, 20, 30, 40)], [2, 1, 0, 0])

    def test_unknown_type_is_reported_on_every_query(self):
        query = "(up-full-reset-search) (up-find-local c: 9999 c: 1)"
        counts = []
        for n in (1, 2):
            ai = self.agent(f"(defrule (true) => {query*n})")
            ai(self.views[0])
            counts.append(ai.approximation_counts["unavailable:object:9999"])
        self.assertGreater(counts[0], 0)
        self.assertEqual(counts[1], 2*counts[0])

    def test_repeated_arithmetic_uses_the_frame_write_hook(self):
        writes = []
        put = host_vm.Frame.put

        def record(frame, goal, value):
            writes.append((goal, value))
            put(frame, goal, value)

        ai = self.agent("""(defrule (true) => (set-goal 30 0)
                            (up-modify-goal 30 c:+ 0) (up-modify-goal 30 g:= 30))""")
        with patch.object(host_vm.Frame, "put", record):
            for view in self.views:
                ai(view)
        self.assertEqual(writes, [(30, 0)] * 9)

    def test_single_empty_and_group_player_facts(self):
        cfg = Match(teams=(None,)*3, limit_s=60)
        world, _ = setup(cfg, seed=11)
        code = """
            (defrule (true) =>
                (up-get-fact 22 0 20) (up-get-player-fact 2 22 0 21)
                (up-get-player-fact 9 22 0 22)
                (up-get-fact-max 203 22 0 23) (up-get-fact-min 203 22 0 24)
                (up-get-fact-sum 203 22 0 25)
                (up-get-player-fact 9 25 absent-line 26)
                (up-get-fact-sum 203 25 absent-line 27))
        """
        ai = for_match(script(code), cfg, 1, seed=11, allow_approximate=True)
        ai(world.observe(1))
        self.assertEqual([ai.goals[k] for k in range(20, 28)], [1, 2, -1, 3, 2, 5, -1, 0])
        self.assertEqual(ai.approximation_counts["unavailable:line:absent-line"], 2)

    def test_search_never_resolves_a_bad_operand_on_an_empty_list(self):
        ai, _ = self.pair("""(defrule (true) => (up-full-reset-search)
                           (up-remove-objects 1 73 g:== 16001) (set-goal 1 1))""")
        self.assertEqual(ai.goals[1], 1)

    def native_pair(self, code, minimum=1, **options):
        py, rust = (self.agent(code, **options) for _ in range(2))
        expected = [self.evaluate(py, view) for view in self.views]
        with use_native_ai(LIBRARY, minimum=minimum) as native:
            native._room = 1  # Force the small-output retry on the first native rule.
            for view, row in zip(self.views, expected):
                self.assertEqual(self.evaluate(rust, view), row)
            self.assertEqual(native.calls["spans"], 1)
            return rust, native.report()

    @needs_library
    def test_native_overlapping_points_distance_and_wrapping(self):
        code = """
            (defrule (true) => (set-goal 1 3) (set-goal 2 4)
                (set-goal 8 0) (set-goal 9 0) (up-get-point-distance 1 8 10)
                (set-goal 3 5) (up-add-point 2 1 c: -2))
            (defrule (true) => (set-goal 6 2147483647) (set-goal 7 -2147483648)
                (up-add-point 6 6 g: 6))
        """
        ai, report = self.native_pair(code)
        self.assertEqual([ai.goals[i] for i in (2, 3, 10)], [-2, -3, 5])
        self.assertEqual(report["rules_native"], 6)
        self.assertGreater(report["calls"]["scan"], 3)

    @needs_library
    def test_distance_boundary_and_an_overlapping_output(self):
        for delta, native_rules in ((2**20, 3), (2**20 + 1, 0)):
            with self.subTest(delta=delta):
                ai, report = self.native_pair(f"""
                    (defrule (true) => (set-goal 1 0) (set-goal 2 1)
                        (set-goal 3 {delta}) (set-goal 4 0)
                        (up-get-point-distance 1 3 1))
                """)
                self.assertEqual(ai.goals[1], delta)
                self.assertEqual(report["rules_native"], native_rules)

    @needs_library
    def test_copy_stays_with_the_host_even_inside_a_native_stretch(self):
        code = """
            (defrule (true) => (set-goal 1 3) (set-goal 2 4))
            (defrule (true) => (up-copy-point 2 1))
            (defrule (true) => (up-add-point 2 1 c: -2))
        """
        ai, report = self.native_pair(code)
        self.assertEqual([ai.goals[2], ai.goals[3]], [-3, -2])
        self.assertEqual(report["rules_native"], 6)
        self.assertEqual(report["python"]["command:up-copy-point"], 3)

    @needs_library
    def test_native_rolls_back_out_of_range_and_host_point_operations(self):
        for op in ("up-get-point-distance 1 4 10", "up-add-point 3 0 c: 1", "up-add-point 16000 2 c: -1"):
            with self.subTest(op=op):
                ai, report = self.native_pair(f"""
                    (defrule (true) => (set-goal 1 2147483647) (up-modify-goal 7 c:+ 1) ({op}))
                """)
                self.assertEqual(report["rules_native"], 0)
                if "16000" in op:
                    self.assertFalse(ai.goals)
                else:
                    self.assertEqual(ai.goals[7], 2)

    @needs_library
    def test_native_avoids_short_mixed_stretches_and_enters_pure_loops(self):
        code = """
            (defrule (true) => (up-full-reset-search))
            (defrule (true) => (up-modify-goal 10 c:+ 1))
            (defrule (up-compare-goal 10 c:< 50) => (up-jump-direct c: 1))
        """
        ai, report = self.native_pair(code, minimum=8)
        self.assertEqual(ai.goals[10], 52)
        self.assertGreater(report["rules_native"], 100)
        self.assertEqual(report["python"]["short-stretch"], 3)

    @needs_library
    def test_player_walk_reads_live_focus_and_returns_before_search(self):
        code = """
            (defrule (true) => (set-strategic-number 251 0) (up-full-reset-search))
            (defrule (up-compare-sn 251 c:>= 8) => (up-jump-direct c: 5))
            (defrule (true) => (up-modify-sn 251 c:+ 1))
            (defrule (player-valid -206) (player-in-game -206) (stance-toward -206 3) =>
                (up-modify-goal 55 c:+ 1) (up-find-remote c: -1 c: 12))
            (defrule (true) => (up-jump-direct c: 1))
            (defrule (true) => (set-strategic-number 249 1))
            (defrule (player-valid -207) (players-stance -207 0) => (set-goal 42 1))
        """
        ai, report = self.native_pair(code, minimum=8)
        self.assertEqual(ai.goals[55], 2)
        self.assertEqual(ai.state.counters["up-find-remote"], 3)
        self.assertEqual(ai.state.counters["player-valid"], 27)
        self.assertGreater(report["rules_native"], 60)
        self.assertEqual(report["python"]["command:up-find-remote"], 3)
        ai, _ = self.native_pair(code, budget=19)
        self.assertFalse(ai.state.counters)

    @needs_library
    def test_dynamic_groups_and_custom_numbers_stay_with_host(self):
        code = """
            (defrule (player-valid -201) => (set-goal 1 1))
            (defrule (player-valid -101) => (set-goal 2 1))
            (defrule (player-in-game 21) => (set-goal 3 1))
            (defrule (player-valid -206) => (set-goal 4 1))
            (defrule (player-valid 1) => (set-goal 5 1))
        """
        ai, report = self.native_pair(code)
        self.assertEqual(ai.goals[1], 1)
        self.assertEqual(ai.goals[5], 1)
        self.assertNotIn(3, ai.goals)
        self.assertGreaterEqual(report["python"]["command:player-valid"], 6)
        self.assertEqual(report["python"]["command:player-in-game"], 3)

    @needs_library
    def test_legacy_layout_uses_no_hosted_instructions(self):
        code = """
            (defrule (true) => (up-add-point 1 2 c: 1))
            (defrule (player-valid 1) => (set-goal 1 8))
            (defrule (true) => (up-modify-goal 1 c:+ 1))
        """
        expected = self.evaluate(self.agent(code), self.views[0])
        with use_native_ai(LIBRARY, minimum=1) as native:
            native.spans = False
            self.assertEqual(self.evaluate(self.agent(code), self.views[0]), expected)
            self.assertEqual(native.calls["layout"], 1)
            self.assertEqual(native.report()["rules_native"], 1)
