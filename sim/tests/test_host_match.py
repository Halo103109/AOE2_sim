"""No private scripts, stored games or model weights are required."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from sim import Order
from sim.match import Match, openings
from sim.per import host_restart
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.language import ScriptError
from sim.per.sources import MappingSource
from sim.session import Limits, ReplayError, codec


def local(per, xs=""):
    data = {"self.per": (('(include "seat")\n' if xs else "")+per).encode()}
    if xs:
        data["seat.xs"] = xs.encode()
    return Package(MappingSource(data), "self.per")


def simple():
    return local("(defrule (true) => (train villager) (disable-self))")


def branching():
    return local("""
#load-if-defined UP-PLAYER-2
(defrule (true) => (set-goal 50 20) (disable-self))
#else
(defrule (true) => (set-goal 50 10) (disable-self))
#end-if
(defrule (true) => (xs-script-call "Count") (generate-random-number 123))
(defrule (goal 51 12) => (train villager))
""", """
int value = 0;
int history = -1;
void Count() {
    if (history == -1) { history = xsArrayCreateInt(2, 0, "branch"); }
    value = value+1;
    xsArraySetInt(history, 1, value);
    xsSetGoal(51, xsGetGoal(50) + xsArrayGetInt(history, 1));
}
""")


class MatchTests(TestCase):
    def test_referee_battle_is_opt_in_grouped_and_detached(self):
        for active in (False, True):
            book = openings()
            if active:
                book.setdefault("systems", {})["projectiles"] = {}
            host = ScriptMatch(Match(), {1: simple(), 2: simple()}, book=book)
            host.run(4)
            before = host.report()
            first = host.referee_battle()
            self.assertEqual(set(first["players"]), {"1", "2"})
            self.assertEqual(first["trajectories"]["enabled"], active)
            self.assertEqual(first["trajectories"]["global"]["launched"], 0)
            self.assertEqual(first["trajectories"]["owners"], {})
            self.assertNotIn("missiles", first["trajectories"])
            first["players"]["1"]["alive"].clear()
            first["trajectories"]["global"]["launched"] = 1
            self.assertNotEqual(first, host.referee_battle())
            self.assertEqual(host.report(), before)
            self.assertFalse(hasattr(host.observe(1), "trajectories"))
            host._game._world.events.pop()
            with self.assertRaisesRegex(ValueError, "trace"):
                host.referee_battle()

    def test_preflight_is_for_the_compiled_seat_and_does_not_execute(self):
        pkg = local("""
#load-if-defined UP-PLAYER-2
(defrule (false) => (up-cc-add-resource c: food c: 1) (tribute-to-player 1 food))
(defrule (false) => (xs-script-call "PrivateFunction"))
#else
(defrule (true) => (up-tribute-to-player 2 wood c: 10))
#end-if
""")
        m = ScriptMatch(Match(), {1: pkg, 2: pkg})
        a, b = m.preflight(1), m.preflight(2)
        self.assertNotEqual(a["script"], b["script"])
        self.assertEqual(a["gaps"], [])
        self.assertEqual([r["reason"] for r in b["gaps"]], ["operand count", "unresolved XS"])
        self.assertEqual(b["denied_resource_actions"], 1)
        self.assertNotIn("PrivateFunction", str(b))
        self.assertNotIn(".per", str(b))
        self.assertEqual(m.operation_counts(2), {})
        for seat in (0, 3, True):
            with self.assertRaises(ValueError):
                m.preflight(seat)

    def test_field_inventory_follows_the_expanded_program_and_preserves_unknowns(self):
        ai = local("""
(defconst attempts 79)
(defrule (true) => (up-get-object-data attempts 20)
 (up-remove-objects 1 79 > 9) (up-clean-search 2 object-data-ballistics 1)
 (up-get-object-type-data c: 4 11 21)
 (up-get-object-data unknown-field 42))
""")
        m = ScriptMatch(Match(), {1: ai, 2: simple()})
        self.assertEqual(m.object_fields(1), {"object": {70: 1, 79: 2}, "type": {11: 1},
                                               "unresolved": {"up-get-object-data": 1}})
        self.assertEqual(m.object_fields(2)["object"], {})
        self.assertEqual(m.operation_counts(1), {})
        with self.assertRaises(ValueError):
            m.object_fields(True)

    def test_operation_counters_are_detached_per_seat_referee_readings(self):
        m = ScriptMatch(Match(), {1: branching(), 2: simple()}, seed=12)
        self.assertEqual(m.operation_counts(1), {})
        m.step()
        counts = m.operation_counts(1)
        self.assertEqual(counts["xs-script-call"], 1)
        self.assertNotIn("xs-script-call", m.operation_counts(2))
        counts["xs-script-call"] = -1
        self.assertEqual(m.operation_counts(1)["xs-script-call"], 1)
        for seat in (0, 3, True):
            with self.assertRaises(ValueError):
                m.operation_counts(seat)

    def test_summary_follows_committed_input_and_does_not_change_a_match(self):
        pkg = local("""(defrule (true) => (set-goal 5 8) (set-strategic-number 77 33))
                     (defrule (true) => (up-modify-goal 5 c:- 1))
                     (defrule (up-compare-goal 5 c:> 2) => (up-jump-direct c: 1))""")
        game = ScriptMatch(Match(), {1: pkg}, humans=[2],
                           schedule=Schedule(auto_gather=True, between_scans=True))
        before = game.scan_summary(1, goals=[5], strategic=[77], rules=[0, 1])
        self.assertIsNone(before["tick"])
        self.assertEqual(before["goals"], {5: -1})
        self.assertEqual(before["strategic"], {77: 0})
        self.assertEqual(before["hits"], {0: 0, 1: 0})
        game.step({2: []})
        original = game.report()
        def observe():
            return game.scan_summary(1, goals=[5, 6], strategic=[77], rules=[0, 1, 2, 1])
        first = observe()
        self.assertEqual(first["tick"], 0)
        self.assertEqual(first["hits"], {0: 1, 1: 6, 2: 5})
        self.assertEqual(first["goals"], {5: 2, 6: -1})
        self.assertEqual(first["strategic"], {77: 33})
        self.assertEqual(first["xs_calls"], 0)
        for key in ("goals", "strategic", "hits"):
            self.assertIsNot(first[key], observe()[key])
        self.assertEqual(original, game.report())
        game.step({2: []})
        self.assertEqual(observe(), first)
        with self.assertRaises(ValueError):
            game.step({})
        self.assertEqual(observe(), first)
        game.step({2: []})
        self.assertEqual(observe()["tick"], 2)
        with self.assertRaises(ValueError):
            game.scan_summary(2)
        for arg in (dict(rules=[3]), dict(goals=[True]), dict(goals=[0]), dict(strategic=[512])):
            with self.assertRaises(ValueError):
                game.scan_summary(1, **arg)

    def test_slot_compilation_independent_xs_and_fork(self):
        pkg = branching()
        cfg = Match()
        first = ScriptMatch(cfg, {2: pkg, 1: pkg}, seed=12)
        self.assertEqual(first.required, ())
        first.step()
        fork = first.fork()
        original = first.report()
        fork.step()
        self.assertEqual(first.report(), original)
        self.assertFalse(fork.frame(2).orders)
        self.assertEqual(fork.frame(1).orders[0].item, "villager")
        self.assertEqual(fork.observe(1).stock[0], 150)
        self.assertEqual(fork.observe(2).stock[0], 200)
        first.step()
        self.assertEqual(first.report(), fork.report())
        r = first.report()
        self.assertEqual(r["scripts"]["1"]["xs_calls"], 2)
        self.assertEqual(r["scripts"]["2"]["xs_calls"], 2)
        self.assertNotEqual(r["scripts"]["1"]["machine_digest"], r["scripts"]["2"]["machine_digest"])
        self.assertFalse(r["training_eligible"])
        for k in (1, 2):
            self.assertIn(f"up-player-{k}", r["inputs"]["scripts"][str(k)]["defines"])
        other = ScriptMatch(cfg, {1: pkg, 2: pkg}, numbers={1: 2, 2: 1}, seed=12)
        other.run(4)
        self.assertTrue(other.frame(2).orders)
        self.assertFalse(other.frame(1).orders)
        self.assertNotEqual(other.report()["input_digest"], r["input_digest"])

    def test_later_seat_failure_publishes_no_earlier_changes(self):
        p = local("""
        (defrule (true) => (set-goal 1 0) (disable-self))
        (defrule (true) => (up-modify-goal 1 c:+ 1))
        (defrule (goal 1 2) => (unsupported-now))""")
        m = ScriptMatch(Match(), {1: branching(), 2: p})
        m.step()
        prior, raw = m.report(), host_restart.dumps(m)
        for _ in range(2):
            with self.assertRaisesRegex(ScriptError, "seat 2, tick 2"):
                m.step()
            self.assertEqual(m.report(), prior)
            self.assertEqual(host_restart.dumps(m), raw)
            self.assertEqual(m.observe(1).stock[0], 200)

    def test_roles_are_explicit_and_cannot_be_overridden(self):
        with self.assertRaises(ValueError):
            ScriptMatch(Match(), {1: simple()})
        for rest in (dict(humans=[1, 2]), dict(humans=[2], idle=[2]),
                     dict(idle=[2], schedules={2: Schedule()})):
            with self.assertRaises(ValueError):
                ScriptMatch(Match(), {1: simple()}, **rest)
        with self.assertRaisesRegex(ScriptError, "seat 2"):
            ScriptMatch(Match(), {1: simple(), 2: local("bad")})
        m = ScriptMatch(Match(teams=(1, 1, 2)), {3: simple()}, humans=(2, 1))
        self.assertEqual(m.required, (1, 2))
        start = m.report()
        mine = m.observe(1).own[0].id
        with self.assertRaises(ValueError):
            m.run(3)
        for orders in ({1: []}, {1: [], 2: [], 3: []}, {1: [], 2: [Order(mine, "idle")]}):
            with self.assertRaises(ValueError):
                m.step(orders)
            self.assertEqual(m.report(), start)
        m.step({1: [Order(mine, "train", item="villager")], 2: []})
        self.assertEqual(m.observe(1).stock[0], 150)
        self.assertEqual(m.observe(2).stock[0], 200)
        self.assertEqual(m.observe(3).stock[0], 150)
        self.assertIn("up-human-enemy", m.report()["inputs"]["scripts"]["3"]["defines"])

    def test_team_and_free_for_all_schedules(self):
        p = simple()
        for teams in ((1, 1, 2, 2), (None, None, None), tuple(range(8))):
            owners = range(1, len(teams)+1)
            m = ScriptMatch(Match(teams=teams), {i: p for i in owners},
                            schedule=Schedule(every=4), schedules={2: Schedule(every=3)})
            self.assertEqual(m.interval, 3)
            with self.assertRaises(ValueError):
                m.step(ticks=4)
            m.run(12)
            r = m.report()
            for i in owners:
                row = r["scripts"][str(i)]
                self.assertEqual(row["scans"], 4 if i == 2 else 3)
                self.assertEqual(row["accepted"], {"train/villager": 1})
                expected = 2 if len(teams) == 4 else 1
                self.assertIn(f"up-{expected}-player-team", r["inputs"]["scripts"][str(i)]["defines"])

    def test_default_does_not_assign_idle_seat_and_reaches_endgame(self):
        p = simple()
        m = ScriptMatch(Match(limit_s=60), {1: p}, idle=(2,), schedule=Schedule(every=60))
        self.assertEqual(m.run(130).status, "timeout")
        self.assertEqual(m.observe(1).pop, 5)
        self.assertEqual(m.observe(2).pop, 4)
        self.assertEqual(m.report()["scripts"]["1"]["completed"], {"trained/villager": 1})
        book = openings()
        book["systems"] = {"endgame": {}}
        f = ScriptMatch(Match(limit_s=60), {1: local("(defrule (true) => (resign))"), 2: p}, book=book)
        turn = f.run(40)
        self.assertEqual(turn.winners, (2,))
        self.assertLess(turn.tick, 40)
        self.assertEqual(f.report()["scripts"]["1"]["accepted"], {"resign": 1})

    def test_helper_counts_and_interleaved_scans(self):
        p = local("""(defrule (true) =>
          (set-strategic-number sn-food-gatherer-percentage 100)
          (up-full-reset-search) (up-find-local c: villager c: 8)
          (up-target-point 0 action-stop -1 -1) (disable-self))""")
        schedule = Schedule(auto_gather=True, between_scans=True)
        for bad in (dict(every=0), dict(between_scans=True), dict(auto_gather=1), dict(budget=4000001)):
            with self.assertRaises(ValueError):
                Schedule(**bad)
        f = ScriptMatch(Match(), {1: p, 2: p}, schedules={1: schedule})
        f.run(2)
        rows = f.report()["scripts"]
        self.assertEqual(rows["1"]["manager_passes"], 1)
        self.assertEqual(rows["1"]["accepted"], {"manager/gather": 3})
        self.assertEqual(rows["2"]["accepted"], {})
        self.assertEqual(f.observe(2).stock, f.observe(1).stock)
        self.assertEqual(rows["2"]["manager_passes"], 0)


class RestartTests(TestCase):
    def test_rebuild_with_xs_rng_and_manual_inputs(self):
        root = ScriptMatch(Match(), {1: branching()}, humans=(2,))
        m = root.fork()
        m.step({2: [Order(m.observe(2).own[0].id, "train", item="villager")]}, ticks=1)
        for _ in range(3):
            m.step({2: []})
        with TemporaryDirectory() as d:
            target = Path(d) / "restart.json"
            expected = host_restart.save(m, target)
            with self.assertRaises(FileExistsError):
                host_restart.save(m, target)
            resumed = host_restart.load(root, target, expected=expected)
            data = target.read_bytes()
            self.assertNotIn(b"xs-script-call", data)
            self.assertNotIn(b"self.per", data)
            self.assertTrue(all(set(row["manual"]) == {"2"} for row in json.loads(data)["payload"]["frames"]))
        self.assertEqual(resumed.report(), m.report())
        for _ in range(4):
            m.step({2: []})
            resumed.step({2: []})
        self.assertEqual(resumed.report(), m.report())
        self.assertEqual(root.turn.tick, 0)

    def test_altered_context_script_state_or_unexpected_commands_rejected(self):
        root = ScriptMatch(Match(), {1: branching()}, idle=(2,))
        m = root.fork()
        m.run(4)
        data = host_restart.dumps(m)
        self.assertEqual(host_restart.loads(root, data).report(), m.report())
        for other in (ScriptMatch(Match(), {1: simple()}, idle=(2,)),
                      ScriptMatch(Match(), {1: branching()}, idle=(2,), seed=3),
                      ScriptMatch(Match(), {1: branching()}, idle=(2,), reverse=True)):
            with self.assertRaises(ReplayError):
                host_restart.loads(other, data)
        with self.assertRaises(ValueError):
            host_restart.loads(m, data)
        with self.assertRaises(ReplayError):
            host_restart.loads(root, data, expected="0"*64)
        original = json.loads(data)["payload"]
        for key, value in (("machines", {"1": "fake"}), ("session", "changed"),
                           ("frames", [{"ticks": 2, "manual": {"1": []}}]),
                           ("frames", [{"ticks": 3, "manual": {}}])):
            with self.assertRaises(ReplayError):
                host_restart.loads(root, codec.document(original | {key: value}, Limits()))
        self.assertEqual(root.turn.tick, 0)

    def test_limits_and_duplicate_keys(self):
        m = ScriptMatch(Match(), {1: simple()}, idle=(2,), limits=Limits(frames=1, ticks=2))
        with self.assertRaises(ValueError):
            m.run(3)
        fresh = m.fork()
        m.step()
        before = m.report()
        with self.assertRaises(ReplayError):
            m.step()
        self.assertEqual(before, m.report())
        with self.assertRaises(ReplayError):
            host_restart.loads(fresh, b'{"x":1,"x":2}')
