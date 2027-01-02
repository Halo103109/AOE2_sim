"""Population, remembered counts and remote search have distinct permissions."""
from unittest import TestCase

from sim import Grid, Slot, World
from sim.economy import audit
from sim.match import Match, openings
from sim.model import amended
from sim.per import Seat, host_snapshot
from sim.per.host_controller import HostController
from sim.per.host_match import Schedule, ScriptMatch
from sim.per.host_restart import machine_digest
from sim.per.language import ScriptError
from sim.session import ReplayError
from sim.tests.test_host_match import local
from sim.tests.test_host_vm import script


TOTAL = "script_enemy_population"
SEEN = "script_seen_unit_count"
FLAGS = {TOTAL: True, SEEN: True}


def readings(player):
    # The owner/handle check and the population answer must not share a pool.
    return f"""
      (defrule (true) => (set-goal 90 -10) (set-goal 92 -10)
        (up-get-player-fact {player} 30 0 91)
        (set-strategic-number sn-focus-player-number {player})
        (up-reset-search 1 1 1 1) (up-reset-filters)
        (up-find-remote c: 904 c: 8) (up-get-search-state 100))
    """ + "".join(f"""
      (defrule (players-population {player} == {k}) => (set-goal 90 {k}))
      (defrule (players-unit-count {player} == {k}) => (set-goal 92 {k}))
    """ for k in range(4))


class PlayerReadings(TestCase):
    def setUp(self):
        w = self.w = World(Grid.plain(80, 40), [Slot(1), Slot(2, stock=(120, 120, 50, 60), age=2)], hz=2)
        w.spawn(2, "town_center", (66, 19))
        w.spawn(2, "villager", (40.5, 19.5))
        w.spawn(1, "town_center", (13, 19))
        w.spawn(1, "villager", (10.5, 18.5))
        self.subject = w.spawn(1, "villager", (16.5, 19.5))
        self.seat = Seat(2, w.grid.rows, {1: (13, 19), 2: (66, 19)}, numbers={4: 2, 7: 1})

    def host(self, options, text=None, *, approximate=True, fast=True):
        return HostController(script(text or readings(7)), self.seat, rules=self.w.rules,
                              book=openings() | options, allow_approximate=approximate, batch_misses=fast)

    def test_only_the_measured_columns_change_even_when_old_tile_is_visible(self):
        tests = [({}, False, False), ({TOTAL: True}, True, False),
                 ({SEEN: True}, False, True), (FLAGS, True, True),
                 (FLAGS | {"script_explored_counts": True}, True, True)]
        cases = [(self.host(opt, fast=fast), total, seen) for opt, total, seen in tests for fast in (False, True)]
        # Echo the six real sampling phases. The two middle hidden observations
        # do not assume that a particular village task remains in effect.
        rows = [(2, 0, 0), (2, 1, 1), (2, 0, 1), (2, 0, 1), (2, 0, 1), (1, 0, 1)]
        for phase, (pop, visible, count) in enumerate(rows):
            if phase in (1, 2):
                self.w.units[self.subject].x = 37.5 if phase == 1 else 16.5
            if phase == 5:
                self.w.kill(self.w.units[self.subject], 0)
            self.w.step()
            v = self.w.observe(2)
            self.assertEqual((self.w.players[1].pop, len(v.visible)), (pop, visible))
            self.assertFalse(v.memory)
            for c, use_total, use_seen in cases:
                readout = (2, v.tick, ((1, pop),)) if use_total else None
                self.assertEqual(c(v, population=readout), ())
                c.acknowledge(v.tick, ())
                selected = pop if use_total else visible
                self.assertEqual([c.goals[i] for i in (90, 91, 102, 92)],
                                 [selected, selected, visible, count if use_seen else visible])
                self.assertEqual("population:enemy-total" in c.approximation_counts, use_total)
                self.assertEqual("count:seen-unit-handles" in c.approximation_counts, use_seen)
                if use_seen:
                    self.assertEqual(c.state.memory["unit_count_handles"], {1: {1}} if count else {})
                self.assertEqual(self.w.observe(2), v)
        for normal, batched in zip(cases[::2], cases[1::2]):
            self.assertEqual(machine_digest(normal[0]), machine_digest(batched[0]))

    def test_unseen_composition_position_and_stock_do_not_affect_the_answer(self):
        other = self.w.fork()
        other.kill(other.units[self.subject], 0)
        other.spawn(1, "militia", (6.5, 5.5))
        other.players[1].stock[0] += 100
        obs = [w.observe(2) for w in (self.w, other)]
        self.assertEqual(*obs)
        digests = []
        for w, v in zip((self.w, other), obs):
            c = self.host(FLAGS, readings(7) + """
              (defrule (true) =>
                (up-get-player-fact 7 31 0 1) (up-get-player-fact 7 32 0 2)
                (up-get-player-fact 7 5 0 3) (up-get-player-fact 7 30 1 4)
                (up-get-focus-fact 30 0 5) (up-get-fact-sum any-enemy 30 0 6)
                (up-get-player-fact 4 30 0 7) (up-get-player-fact 8 30 0 8))
              (defrule (players-population focus-player > 0) => (set-goal 9 1))
              (defrule (players-population any-enemy > 0) => (set-goal 10 1))
              (defrule (players-unit-type-count 7 militia > 0) => (set-goal 11 1))
            """)
            self.assertFalse(c(v, population=(2, 0, ((1, w.players[1].pop),))))
            self.assertEqual([c.goals[i] for i in range(1, 9)], [0, 0, -1, 0, 0, 0, v.pop, -1])
            self.assertEqual(c.approximation_counts["population:enemy-total"], 5)
            self.assertFalse({9, 10, 11}.intersection(c.goals))
            self.assertEqual((c.goals[91], c.goals[102]), (2, 0))
            digests.append(machine_digest(c))
        self.assertEqual(*digests)

    def test_no_retargeting_or_privileged_read_on_malformed_input(self):
        v = self.w.observe(2)
        c = self.host(FLAGS)
        clean = machine_digest(c)
        for bad in (None, (1, 0, ((1, 2),)), (2, 1, ((1, 2),)), (2, 0, ()), (2, 0, ((2, 2),)),
                    (2, 0, ((1, -1),)), (2, 0, ((1, True),)), (2, 0, ((1, 2, 3),)),
                    (2, 0, ((1, 2), (1, 2))), (2, 0, [(1, 2)])):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "population"):
                c(v, population=bad)
            self.assertIsNone(c.last_view)
            self.assertEqual(machine_digest(c), clean)
        rows = (2, 0, ((1, 2),))
        with self.assertRaisesRegex(ValueError, "population"):
            self.host({})(v, population=rows)
        with self.assertRaisesRegex(ValueError, "population"):
            c(amended(v, allies=(1, 2)), population=rows)
        with self.assertRaisesRegex(ValueError, "population"):
            c(amended(v, active_players=(2,)), population=rows)
        self.assertEqual(c(v, population=rows), ())
        self.assertEqual(c(v, population=rows), ())
        with self.assertRaisesRegex(ValueError, "different enemy population"):
            c(v, population=(2, 0, ((1, 1),)))
        self.assertEqual(c.goals[91], 2)

    def test_seen_handle_is_deduplicated_and_never_turns_into_a_target(self):
        c = self.host({SEEN: True})
        self.w.units[self.subject].x = 37.5
        v = self.w.observe(2)
        for tick in (0, 20):
            c(amended(v, tick=tick))
            self.assertEqual(c.goals[92], 1)
        for tick, count in ((599, 1), (600, 0)):
            c(amended(v, visible=(), tick=tick))
            self.assertEqual((c.goals[92], c.goals[102]), (count, 0))

    def test_a_synthetic_threshold_can_pay_once_but_cannot_select_a_hidden_villager(self):
        # Self-authored probe. This does not assert a threshold for any external AI.
        self.w.spawn(2, "barracks", (60.5, 15.5))
        for enabled in (False, True):
            w = self.w.fork()
            view = w.observe(2)
            c = self.host({TOTAL: enabled}, readings(7) + """
              (defrule (players-population 7 == 2) (can-train 93) => (train 93))
            """)
            self.assertFalse(view.visible or view.memory)
            orders = c(view, population=(2, 0, ((1, 2),)) if enabled else None)
            self.assertEqual(c.goals[102], 0)
            self.assertEqual([(o.verb, o.item) for o in orders], [("train", "spearman")] if enabled else [])
            receipt = w.issue({2: orders})
            self.assertEqual([r[2] for r in receipt], [""] if enabled else [])
            c.acknowledge(0, receipt)
            self.assertEqual(w.observe(2).stock, (85, 95, 50, 60) if enabled else view.stock)
            for _ in range(44):
                self.assertFalse(any(u.kind == "spearman" for u in w.observe(2).own))
                w.step()
                audit(w)
            self.assertEqual(sum(u.kind == "spearman" for u in w.observe(2).own), int(enabled))

    def test_nonempty_contact_set_round_trips_only_under_the_same_policy(self):
        def make(enabled):
            book = openings()
            book["start"] = [*book["start"], ["archer", 10, 0], ["archer", 10, 2]]
            return ScriptMatch(Match(spacing=25), {2: local(readings(1))}, idle=(1,), seed=3,
                               schedule=Schedule(every=1, allow_approximate=True), book=book | {SEEN: enabled})

        game = make(True)
        game.run(1)
        self.assertEqual(game.scan_summary(2, goals=(92,))["goals"], {92: 2})
        point = host_snapshot.dumps(game)
        wrong = make(False)
        before = host_snapshot.dumps(wrong)
        with self.assertRaises(ReplayError):
            host_snapshot.loads(wrong, point)
        self.assertEqual(host_snapshot.dumps(wrong), before)
        copy = host_snapshot.loads(make(True), point)
        for session in (game, copy):
            self.assertEqual(session._policy(2).ai.state.memory["unit_count_handles"], {1: {1, 2}})
            session.run(6)
        self.assertEqual(host_snapshot.dumps(game), host_snapshot.dumps(copy))

    def test_observation_failure_does_not_commit_a_seen_handle(self):
        self.w.units[self.subject].x = 37.5
        c = self.host(FLAGS, readings(7) + "(defrule (true) => (up-jump-direct c: 999))")
        v = self.w.observe(2)
        before = machine_digest(c)
        with self.assertRaisesRegex(ScriptError, "invalid jump to 999"):
            c(v, population=(2, 0, ((1, 2),)))
        self.assertEqual(machine_digest(c), before)
        self.assertIsNone(c._last_population)
        self.assertIsNone(c.last_view)

    def test_strict_or_unbound_driver_rejected_and_default_unchanged(self):
        for key in FLAGS:
            with self.assertRaisesRegex(ValueError, key):
                self.host({key: True}, approximate=False)
            with self.assertRaisesRegex(ValueError, key):
                self.host({key: 1})
        with self.assertRaisesRegex(ValueError, TOTAL):
            ScriptMatch(Match(), {2: local(readings(1))}, idle=(1,), book=openings() | FLAGS,
                        schedule=Schedule(allow_approximate=True))
        a, b = self.host({}), self.host({TOTAL: False, SEEN: False})
        for c in (a, b):
            c(self.w.observe(2))
        self.assertEqual(machine_digest(a), machine_digest(b))
