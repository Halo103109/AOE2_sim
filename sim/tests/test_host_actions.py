"""Compare repeated standard-host actions with the scalar interpreter."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from sim.match import Match, setup
from sim.native.ai import use_native_ai
from sim.per import host_actions
from sim.per.host_controller import for_match
from sim.per.host_restart import machine_digest
from sim.per.host_services import Services
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script
from sim.tests.test_native_ai import LIBRARY, needs_library


_LIST = """
    (defrule (true) =>
        (up-full-reset-search)
        (up-find-local c: villager c: 2)
        (up-get-search-state 10)
        (up-modify-goal 80 c:+ 1)
        (up-set-target-object 1 g: 80)
        (up-get-object-data 0 20)
        (up-remove-objects 1 -1 c:== 0)
        (up-get-search-state 14)
        (up-set-target-object 1 c: 0)
        (up-get-object-data 0 21)
        (up-set-target-by-id g: 20)
        (up-get-object-data 0 22))
"""


class ActionTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = Match(limit_s=60)
        world, _ = setup(cls.config, seed=11)
        cls.views = []
        for tick in range(0, 4*world.hz, world.hz):
            if tick:
                world.advance(until=tick)
            cls.views.append(world.observe(1))

    def pair(self, code, **options):
        program = script(code)
        return [for_match(program, self.config, 1, seed=11, batch_misses=fast, **options)
                for fast in (False, True)]

    def observe(self, ai, view):
        orders = ai(view)
        return (orders, machine_digest(ai), ai.steps, ai.fired, ai.batched, ai.xs_calls,
                ai.approximation_counts, ai.first_approximation, ai.blocked)

    def compare(self, agents, view):
        plain, fast = agents
        self.assertEqual(self.observe(plain, view), self.observe(fast, view))

    def rejected(self, agents, view):
        errors = []
        for ai in agents:
            before = machine_digest(ai)
            with self.assertRaises(ScriptError) as caught:
                ai(view)
            err = caught.exception
            errors.append((str(err), err.kind, err.reason, err.operation, err.rule, err.xs_calls))
            self.assertEqual(before, machine_digest(ai))
        self.assertEqual(*errors)
        return errors[0]

    def test_late_bound_targets_search_and_failed_selection(self):
        agents = self.pair(_LIST, allow_approximate=True)
        self.compare(agents, self.views[0])
        ai = agents[1]
        first, second = ai.goals[20], ai.goals[21]
        self.assertNotEqual(first, second)
        self.assertEqual(ai.goals[22], first)
        with patch.object(host_actions, "run", wraps=host_actions.run) as run:
            for view in self.views[1:]:
                self.compare(agents, view)
                self.assertEqual([ai.goals[k] for k in (10, 14, 20, 21, 22)], [2, 1, second, second, second])
            self.assertEqual(run.call_count, 3)

    def test_relative_and_indirect_jumps_still_finish_the_list(self):
        agents = self.pair("""
            (defrule (true) => (set-goal 10 0) (set-goal 11 1) (set-goal 15 5))
            (defrule (true) => (up-modify-goal 10 g:+ 11))
            (defrule (up-compare-goal 10 c:< 3) => (up-jump-rule -2) (up-modify-goal 12 c:+ 1))
            (defrule (true) => (up-jump-direct g: 15) (up-modify-goal 14 c:+ 1))
            (defrule (true) => (up-modify-goal 0 c:+ 1))
            (defrule (true) => (up-modify-goal 16 c:= 2147483647) (up-modify-goal 16 g:+ 11))
        """)
        for i, view in enumerate(self.views):
            self.compare(agents, view)
            self.assertEqual([agents[1].goals[k] for k in (10, 12, 14, 16)], [3, 2*i+1, i, -2147483648])

    def test_warm_indirect_jump_uses_changed_register_and_rolls_back(self):
        agents = self.pair("""
            (defrule (true) => (up-modify-goal 10 c:+ 1) (up-jump-direct g: 12))
            (defrule (true) => (set-goal 12 99))
        """)
        for ai in agents:
            ai.goals[12] = 1
        self.compare(agents, self.views[0])
        self.assertEqual(self.rejected(agents, self.views[1])[1], "control-flow")

    def test_repeated_diagnostics_and_strict_failure(self):
        agents = self.pair("""
            (defrule (true) => (up-modify-goal 5 c:+ 3-note)
                (up-modify-goal 6 c:+ 1) (up-modify-goal 7 c:/ 0))
        """, allow_approximate=True)
        for view in self.views[:2]:
            self.compare(agents, view)
            self.assertEqual(agents[1].approximation_counts["number:numeric-prefix"], 1)
            self.assertNotIn(7, agents[1].goals)
        for ai in agents:
            ai.allow_approximate = False
        self.assertEqual(self.rejected(agents, self.views[2])[1], "approximate")

    def test_fork_cannot_publish_into_parent_and_constants_redecode(self):
        agents = self.pair("""
            (defrule (true) => (up-modify-goal 9 c:= dynamic) (up-modify-goal 8 c:+ 1))
            (defrule (goal 8 1) => (up-modify-goal 6 c:+ 1))
        """, constants={"dynamic": 11})
        self.compare(agents, self.views[0])
        parent = agents[1]
        original = parent.machine._predicates
        self.assertIsNone(original[-1][1])
        branches = deepcopy(agents)
        self.compare(branches, self.views[1])
        self.assertIsNotNone(branches[1].machine._predicates[-1][1])
        self.assertIs(parent.machine._predicates, original)
        self.assertIsNone(original[-1][1])
        for ai in branches:
            ai.constants["dynamic"] = 15
        self.compare(branches, self.views[2])
        self.assertEqual(branches[1].goals[9], 15)
        self.assertEqual(parent.goals[9], 11)
        self.assertNotIn(6, parent.goals)

    def test_failed_scan_cannot_publish_a_partial_table(self):
        agents = self.pair("""
            (defrule (true) => (up-modify-goal 3 c:+ 1))
            (defrule (true) => (up-get-search-state 15998))
        """)
        self.assertEqual(self.rejected(agents, self.views[0])[3], "up-get-search-state")
        self.assertEqual(agents[1].machine._predicates[-1], (None, None))

    def test_counter_order_and_budget_after_warmup(self):
        agents = self.pair("""
            (defrule (true) => (up-modify-goal 10 c:+ 1) (up-jump-direct c: 1))
            (defrule (true) => (up-modify-goal 11 c:+ 1) (up-jump-direct c: 2))
            (defrule (true) => (up-modify-goal 12 c:+ 1))
        """)
        self.compare(agents, self.views[0])
        for ai in agents:
            ai.machine.budget = 2
        error = self.rejected(agents, self.views[1])
        self.assertEqual((error[1], error[4]), ("budget", 2))
        for ai in agents:
            ai.machine.budget = 3
        self.compare(agents, self.views[2])
        self.assertEqual(agents[1].state.counters["up-modify-goal"], 6)

    def test_service_diagnostics_are_recorded_each_time(self):
        agents = self.pair("""
            (defrule (true) => (up-full-reset-search) (up-find-local c: villager c: 1)
                (up-set-target-object 1 c: 0) (up-get-object-data 47 7)
                (up-get-object-data 47 8))
        """, allow_approximate=True)
        for view in self.views[:3]:
            self.compare(agents, view)
            self.assertEqual(agents[1].approximation_counts["point:medium-only"], 2)
        for ai in agents:
            ai.allow_approximate = False
        self.assertEqual(self.rejected(agents, self.views[3])[1:4],
                         ("approximate", "point:medium-only", "up-get-object-data"))

    def test_instrumented_host_and_detail_keep_the_original_route(self):
        agents = self.pair(_LIST, allow_approximate=True)
        self.compare(agents, self.views[0])
        calls = []
        invoke = Services.invoke

        def watch(service, frame, row, fact):
            calls.append(row)
            return invoke(service, frame, row, fact)

        with patch.object(host_actions, "run", side_effect=AssertionError("instrumented")):
            with patch.object(Services, "invoke", watch):
                self.compare(agents, self.views[1])
                self.assertEqual([r[0] for r in calls].count("up-get-search-state"), 4)
            for ai in agents:
                ai.detail = True
            self.compare(agents, self.views[2])

    def test_class_probe_keeps_literal_cache_and_observes_cold_and_warm_calls(self):
        agents = self.pair("(defrule (true) => (up-get-search-state 7))")
        fast = agents[1]
        seen = []
        invoke = Services.invoke

        def watch(service, frame, row, fact):
            if row[0] == "up-get-search-state":
                seen.append((row, fact))
            return invoke(service, frame, row, fact)

        with patch.object(Services, "invoke", watch):
            self.compare(agents, self.views[0])
        self.assertEqual(fast.machine._predicates[4].get("7"), 7)
        self.assertIsNone(fast.machine._predicates[-1][0])

        self.compare(agents, self.views[1])
        prepared = fast.machine._predicates[-1]
        self.assertIsNotNone(prepared[0])
        with patch.object(Services, "invoke", watch):
            self.compare(agents, self.views[2])
        self.assertIs(fast.machine._predicates[-1], prepared)
        self.assertEqual(seen, [(("up-get-search-state", "7"), False)] * 4)

    @needs_library
    def test_native_register_bank_and_host_actions_share_writes(self):
        agents = self.pair(_LIST, allow_approximate=True)
        expected = [self.observe(agents[0], view) for view in self.views]
        with use_native_ai(LIBRARY), patch.object(host_actions, "run", wraps=host_actions.run) as run:
            for view, row in zip(self.views, expected):
                self.assertEqual(self.observe(agents[1], view), row)
            self.assertGreater(run.call_count, 0)
