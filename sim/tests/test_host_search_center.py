"""Which search centers a strict scan accepts from up-set-precise-target-point.

The command is documented as up-set-target-point without the map bounds, and as
expecting a point x100. Nothing public says how up-filter-distance reads such a
point. A center therefore counts only if this scan proves that it is a map tile,
where both setters store the same pair. Every other source must keep stopping
the scan whenever the scale would decide about a candidate.
"""
from dataclasses import fields
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless

from sim import Grid, Slot, World
from sim.match import Match
from sim.native import ai as native
from sim.per import Seat, host_restart, host_snapshot
from sim.per.host_controller import HostController
from sim.per.host_match import Package, ScriptMatch
from sim.per.host_vm import State
from sim.per.language import ScriptError
from sim.per.sources import MappingSource
from sim.tests.test_host_vm import script

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = os.environ.get("SIM_NATIVE_AI_LIBRARY") or os.environ.get("SIM_NATIVE_LIBRARY", "")
REASON = "point:unchecked-search-center"
SELECT = "(up-full-reset-search) (up-find-local c: villager c: 1) (up-set-target-object 1 c: 0)"
# The villager stands on tile (10, 8). The gold is 1.6 tiles from its corner.
HERE = SELECT + "(up-get-point position-object 61)"
PRECISE, PLAIN = "up-set-precise-target-point", "up-set-target-point"
XS = """void Touch() { xsSetGoal(62, xsGetGoal(62)); }
void Other() { xsSetGoal(90, xsGetGoal(61)); }"""


def search(high=3, low=-1, out=71):
    return f"""(up-filter-status c: 3 c: 0) (up-filter-distance c: {low} c: {high})
        (up-find-resource c: gold c: 8) (up-get-search-state {out})"""


def rule(*body, when="(true)"):
    return f"(defrule {when} => {' '.join(body)})"


class Case(TestCase):
    def fixture(self, body, *, gold=((11.5, 8.5),), xs="", **options):
        grid = Grid.plain(40, 27)
        w = World(grid, [Slot(1), Slot(2)], hz=2, systems={"harvest": {}, "construction": {}})
        w.spawn(1, "town_center", (5, 7))
        w.spawn(2, "town_center", (33, 20))
        w.spawn(1, "villager", (10.5, 8.5))
        for x, y in gold:
            w.resource("gold", (x, y), 180)
            w.spawn(1, "archer", (x-1, y-1))     # keeps it in sight
        seat = Seat(1, grid.rows, {1: (5, 7), 2: (33, 20)})
        return w, HostController(script(body, xs), seat, rules=w.rules, **options)

    def accepts(self, body, found=1, *, goal=73, **options):
        w, ai = self.fixture(body, **options)
        ai(w.observe(1))
        self.assertEqual(ai.goals[goal], found)
        self.assertFalse(ai.state.approximations)
        return ai

    def refuses(self, body, **options):
        w, ai = self.fixture(body, **options)
        before = host_restart.machine_digest(ai)
        with self.assertRaises(ScriptError) as caught:
            ai(w.observe(1))
        self.assertEqual((caught.exception.kind, caught.exception.reason), ("approximate", REASON))
        self.assertEqual(host_restart.machine_digest(ai), before)  # nothing committed
        return caught.exception


class SourceTests(Case):
    def test_reported_case_and_its_two_controls(self):
        literal = "(set-goal 61 10) (set-goal 62 8)"
        self.accepts(rule(HERE, f"({PRECISE} 61)", search()))
        for source in (HERE, literal):
            with self.subTest(source=source):
                self.accepts(rule(source, f"({PRECISE} 61)", search(40)))
                self.accepts(rule(source, f"({PLAIN} 61)", search()))
        # The same numbers written by the script do not name their unit.
        error = self.refuses(rule(literal, f"({PRECISE} 61)", search()))
        self.assertEqual((error.rule, error.operation), (0, "up-find-resource"))

    def test_a_proven_center_selects_exactly_what_the_plain_setter_selects(self):
        gold = ((11.5, 8.5), (14.5, 8.5), (10.5, 12.5), (25.5, 20.5))
        for low, high, count in ((-1, 1, 0), (-1, 3, 1), (3, -1, 3), (3, 5, 2), (5, 40, 1), (40, -1, 0)):
            with self.subTest(low=low, high=high):
                for setter in (PRECISE, PLAIN):
                    self.accepts(rule(HERE, f"({setter} 61)", search(high, low)), count, gold=gold)

    def test_copies_and_tile_bounds_keep_the_unit(self):
        for name, step, goal in (
                ("copy", "(up-copy-point 80 61)", 80),
                ("copy of a copy", "(up-copy-point 80 61) (up-copy-point 90 80)", 90),
                ("overlapping copy", "(up-copy-point 62 61)", 62),
                ("bound", "(up-bound-point 80 61)", 80),
                ("tile border", "(up-bound-precise-point 61 0 c: 2)", 61),
                ("unrelated writes", "(set-goal 60 1) (set-goal 63 1) (set-strategic-number 61 1)", 61)):
            with self.subTest(name):
                self.accepts(rule(HERE, step, f"({PRECISE} {goal})", search()))

    def test_object_tiles_are_a_source_and_hundredths_are_not(self):
        for command in ("up-get-object-data 8 61) (up-get-object-data 9 62",
                        "up-get-object-data object-data-point-x 61) (up-get-object-data object-data-point-y 62"):
            with self.subTest(command):
                self.accepts(rule(SELECT, f"({command})", f"({PRECISE} 61)", search()),
                             constants={"object-data-point-x": 8, "object-data-point-y": 9})
        self.refuses(rule(SELECT, "(up-get-object-data 38 61) (up-get-object-data 39 62)",
                          f"({PRECISE} 61)", search(-1, 3)))
        self.refuses(rule(SELECT, "(up-get-object-data 9 61) (up-get-object-data 8 62)",
                          f"({PRECISE} 61)", search(5)))

    def test_every_rewrite_withdraws_the_source(self):
        for name, step in (
                ("same x", "(set-goal 61 10)"), ("same y", "(set-goal 62 8)"),
                ("same pair", "(set-goal 61 10) (set-goal 62 8)"), ("other y", "(set-goal 62 9)"),
                ("add zero", "(up-modify-goal 61 c:+ 0)"), ("assign itself", "(up-modify-goal 62 g:= 62)"),
                ("there and back", "(up-modify-goal 61 c:* 100) (up-modify-goal 61 c:/ 100)"),
                ("flag", "(up-modify-flag 62 c:+ 8)"), ("indirect", "(up-set-indirect-goal c: 61 c: 10)"),
                ("indirect read", "(set-goal 90 10) (up-get-indirect-goal c: 90 61)"),
                ("XS", '(xs-script-call "Touch")'),
                ("other result", "(up-get-point-distance 61 61 62) (set-goal 62 8)"),
                ("unknown copy", "(set-goal 80 10) (set-goal 81 8) (up-copy-point 61 80)")):
            with self.subTest(name):
                self.refuses(rule(HERE, step, f"({PRECISE} 61)", search()), xs=XS)
        # Reading registers is not a rewrite.
        self.accepts(rule(HERE, '(xs-script-call "Other") (up-modify-goal 91 g:= 61)',
                          f"({PRECISE} 61)", search()), xs=XS)

    def test_a_rewrite_in_an_earlier_condition_or_batched_loop_counts(self):
        self.refuses(rule(HERE) + rule("(do-nothing)", when="(up-modify-goal 61 c:+ 0)")
                     + rule(f"({PRECISE} 61)", search()))
        loop = (rule(HERE, "(set-goal 10 5000)")
                + rule("(do-nothing)", when="(up-set-target-by-id g: 10)")
                + rule("{}", "(up-modify-goal 10 c:+ 1)")
                + rule("(up-jump-rule -3)", when="(up-compare-goal 10 c:< 9000)")
                + rule(f"({PRECISE} 61)", search()))
        for batch in (False, True):
            with self.subTest(batch=batch):
                self.refuses(loop.format("(set-goal 61 10)"), batch_misses=batch)
                ai = self.accepts(loop.format("(set-goal 60 10)"), batch_misses=batch)
                self.assertEqual(ai.batched > 0, batch)
                # Four passes run one by one. Here every rewrite falls into the batch.
                window = "(up-compare-goal 10 c:> 5003) (up-compare-goal 10 c:< 8000)"
                late = loop.format("(do-nothing)").replace(
                    "(defrule (true) => (do-nothing)",
                    rule("(set-goal 61 10)", when=window) + "(defrule (true) =>")
                self.refuses(late.replace("up-jump-rule -3", "up-jump-rule -4"), batch_misses=batch)

    def test_arithmetic_and_scaled_points_stay_unknown(self):
        for name, step, limits in (
                ("documented x100", "(up-modify-goal 61 c:* 100) (up-modify-goal 62 c:* 100)", (3,)),
                ("register assignment", "(up-modify-goal 80 g:= 61) (up-modify-goal 81 g:= 62)"
                                        "(up-copy-point 61 80)", (3,)),
                ("offset", "(up-get-point position-zero 80) (up-add-point 61 80 c: 1)", (3,)),
                ("interpolation", "(up-get-point position-zero 80) (up-lerp-tiles 61 80 c: 0)", (3,)),
                ("hundredths border", "(up-bound-precise-point 61 1 c: 0)", (3,)),
                ("one of a pair", "(up-get-object-data 8 80) (set-goal 81 8) (up-copy-point 61 80)", (3,))):
            with self.subTest(name):
                self.refuses(rule(HERE, step, f"({PRECISE} 61)", search(*limits)))
        # Between two proven pairs lies y of one and x of the other.
        self.refuses(rule(HERE, "(up-copy-point 63 61)", f"({PRECISE} 62)", search(5)))
        # An overlapping copy leaves its own source with x twice.
        self.refuses(rule(HERE, "(up-copy-point 62 61)", f"({PRECISE} 61)", search()))


class KeptCopyTests(Case):
    """A script keeps a copy of a map point, works on other points and searches from the copy."""
    # Work on any pair of goals {0}, {1}. None of it can keep the pair's unit.
    WORK = ("(up-add-point {0} {2} c: 3)", "(up-lerp-tiles {0} {2} c: 4)", "(up-lerp-percent {0} {2} c: 50)",
            "(up-cross-tiles {0} {2} c: 2)", "(up-modify-goal {0} c:* 100) (up-modify-goal {1} c:* 100)",
            "(set-goal {0} 1) (set-goal {1} 1)", "(up-get-object-data 38 {0}) (up-get-object-data 39 {1})")
    # Source, kept copy and another point: apart, adjacent, and in reverse order.
    LAYOUTS = ((61, 80, 90), (61, 63, 65), (204, 202, 200), (5001, 41, 15997))

    def body(self, work, layout, *, target=1, setter=PRECISE, high=3):
        """work is a list of (command template, index of the point it changes). One rule per step."""
        source, kept, other = layout
        steps = [f"{SELECT} (up-get-point position-object {source})", f"(up-copy-point {kept} {source})",
                 f"(up-get-point position-center {other})"]
        for command, index in work:
            goal = layout[index]
            steps.append(command.format(goal, goal+1, layout[index-1]))
        return "".join(map(rule, (*steps, f"({setter} {layout[target]})", search(high, out=301))))

    def test_work_on_other_points_leaves_the_copy_usable(self):
        for layout in self.LAYOUTS:
            for command in self.WORK:
                for changed in ((2,), (0,), (2, 0)):
                    with self.subTest(layout=layout, command=command, changed=changed):
                        work = [(command, i) for i in changed]
                        ai = self.accepts(self.body(work, layout), goal=303)
                        self.assertEqual(ai.state.memory["point"], (10, 8))
        everything = [(command, i) for command in self.WORK for i in (2, 0)]
        self.accepts(self.body(everything, self.LAYOUTS[0]), goal=303)

    def test_the_same_work_on_the_point_used_is_refused(self):
        for layout in self.LAYOUTS:
            for command in self.WORK:
                with self.subTest(layout=layout, command=command):
                    # Wide enough for both readings of a moved point to differ.
                    w, ai = self.fixture(self.body([(command, 1)], layout), allow_approximate=True)
                    ai(w.observe(1))
                    x, y = ai.state.memory["point"]
                    raw, scaled = (((11.5-x/k)**2 + (8.5-y/k)**2)**.5 for k in (1, 100))
                    high = int((raw+scaled) / 2)
                    self.assertTrue(min(raw, scaled) < high < max(raw, scaled))
                    self.refuses(self.body([(command, 1)], layout, high=high))

    def test_the_kept_copy_does_not_vouch_for_other_points(self):
        # Work on a point that is not the copy, then search from that very point.
        for target in (0, 2):
            with self.subTest(target=target):
                self.refuses(self.body([("(set-goal {0} 10) (set-goal {1} 8)", target)], self.LAYOUTS[0],
                                       target=target))
        # A copy of an unknown pair is no better than the pair.
        self.refuses(rule("(set-goal 61 10) (set-goal 62 8)") + rule("(up-copy-point 80 61)")
                     + rule("(up-get-point position-center 61)") + rule(f"({PRECISE} 80)", search()))

    def test_radius_selects_the_same_objects_as_the_plain_setter(self):
        gold = ((11.5, 8.5), (14.5, 8.5), (10.5, 12.5))
        for high, count in ((1, 0), (3, 1), (5, 3)):
            for setter in (PRECISE, PLAIN):
                with self.subTest(high=high, setter=setter):
                    self.accepts(self.body([(self.WORK[0], 2), (self.WORK[4], 0)], self.LAYOUTS[0],
                                           setter=setter, high=high), count, goal=303, gold=gold)


class EdgeTests(Case):
    def test_first_and_last_tile_are_inside(self):
        first = rule("(up-get-point position-zero 61)", f"({PRECISE} 61)", search())
        self.accepts(first, gold=((1.5, 1.5),))
        # position-map-size is one past the last tile on both axes.
        last = "(up-get-point position-map-size 61) (up-bound-point 63 61)"
        ai = self.accepts(rule(last, f"({PRECISE} 63)", search()), gold=((38.5, 25.5),))
        self.assertEqual((ai.goals[63], ai.goals[64], ai.state.memory["point"]), (39, 26, (39, 26)))

    def test_points_past_the_edge_are_not_silently_bounded(self):
        body = rule("(up-get-point position-map-size 61)", "({} 61)", search())
        self.refuses(body.format(PRECISE), gold=((38.5, 25.5),))
        ai = self.accepts(body.format(PLAIN), gold=((38.5, 25.5),))
        self.assertEqual(ai.state.memory["point"], (39, 26))

    def test_missing_positions_and_negative_values(self):
        near = dict(gold=((1.5, 1.5),))
        missing = "(up-full-reset-search) (up-get-point position-object 61)"
        body = rule(missing, "({} 61)", search(3))
        error = self.refuses(body.format(PRECISE), **near)
        self.assertEqual(error.operation, "up-find-resource")
        self.accepts(body.format(PLAIN), **near)
        # The failure value does not become a tile by moving it into the map.
        self.refuses(rule(missing, "(up-bound-precise-point 61 0 c: 5)", f"({PRECISE} 61)", search()), **near)
        for x, y in ((-1, 8), (10, -8), (-3, -3)):
            with self.subTest(pair=(x, y)):
                self.refuses(rule(f"(set-goal 61 {x}) (set-goal 62 {y})", f"({PRECISE} 61)", search(20, 6)),
                             gold=((4.5, 3.5),))
        # No object means no coordinate either, although the read stores -1.
        for step in ("(do-nothing)", "(up-bound-precise-point 61 0 c: 5)"):
            self.refuses(rule("(up-get-object-data 8 61) (up-get-object-data 9 62)", step,
                              f"({PRECISE} 61)", search()), **near)

    def test_equal_decisions_need_no_proof(self):
        for low, high, found in ((-1, 40, 1), (40, -1, 0), (-1, -1, 1)):
            with self.subTest(low=low, high=high):
                self.accepts(rule("(set-goal 61 10) (set-goal 62 8)", f"({PRECISE} 61)", search(high, low)), found)


class TargetTests(Case):
    def test_the_last_setter_decides(self):
        literal = "(set-goal 80 10) (set-goal 81 8)"
        proven, unknown, plain = f"({PRECISE} 61)", f"({PRECISE} 80)", f"({PLAIN} 80)"
        self.refuses(rule(HERE, literal, proven, unknown, search()))
        self.refuses(rule(HERE, literal, plain, unknown, search()))
        self.accepts(rule(HERE, literal, unknown, proven, search()))
        self.accepts(rule(HERE, literal, unknown, plain, search()))
        # One scan may use each in turn. The refusal belongs to the unknown one.
        error = self.refuses(rule(HERE, literal, proven, search()) + rule("(up-full-reset-search)", unknown, search()))
        self.assertEqual(error.rule, 1)

    def test_the_target_is_a_value_not_a_reference_to_its_goals(self):
        later = "(set-goal 61 825) (set-goal 62 975)"
        ai = self.accepts(rule(HERE, f"({PRECISE} 61)", later, search()))
        self.assertEqual((ai.state.memory["point"], ai.goals[61]), ((10, 8), 825))
        self.refuses(rule("(set-goal 61 10) (set-goal 62 8)", f"({PRECISE} 61)", HERE, search()))

    def test_resets_clear_filters_but_never_change_the_target_unit(self):
        for reset in ("(up-full-reset-search)", "(up-reset-filters)", "(up-reset-search 1 1 1 1)"):
            with self.subTest(reset):
                self.accepts(rule(HERE, f"({PRECISE} 61)", reset, search()))
                self.refuses(rule("(set-goal 61 10) (set-goal 62 8)", f"({PRECISE} 61)", reset, search()))
        self.accepts(rule("(set-goal 61 10) (set-goal 62 8)", f"({PRECISE} 61)", "(up-filter-distance c: -1 c: 3)",
                          "(up-reset-filters) (up-filter-status c: 3 c: 0) (up-find-resource c: gold c: 8)",
                          "(up-get-search-state 71)"))

    def test_reading_the_target_back_adds_no_evidence(self):
        again = "(up-get-point position-point 80)"
        self.accepts(rule(HERE, f"({PRECISE} 61)", again, f"({PRECISE} 80)", search()))
        self.accepts(rule(HERE, f"({PLAIN} 61)", again, f"({PRECISE} 80)", search()))
        self.refuses(rule("(set-goal 61 10) (set-goal 62 8)", f"({PRECISE} 61)", again, f"({PRECISE} 80)", search()))
        # The initial target belongs to the simulator. No script has set it.
        self.refuses(rule(again, f"({PRECISE} 80)", search(8)))

    def test_other_readers_of_the_target_are_unchanged(self):
        read = "(up-get-object-data 44 91) (up-get-object-data 45 92) (up-get-object-data 80 93)"
        ai = self.accepts(rule(HERE, f"({PRECISE} 61)", read, search()))
        self.assertEqual([ai.goals[i] for i in (91, 92, 93)], [1, 71, 1338])
        w, ai = self.fixture(rule(SELECT, "(set-goal 61 1050) (set-goal 62 950)", f"({PRECISE} 61)", read))
        ai(w.observe(1))
        self.assertEqual((ai.state.memory["point"], ai.goals[93]), ((1050, 950), 100))


class LifetimeTests(Case):
    def test_evidence_ends_with_its_scan(self):
        once = "(disable-self)"
        bodies = {
            "goals": rule(HERE, once) + rule(f"({PRECISE} 61)", search(), when="(game-time >= 1)"),
            "target": rule(HERE, f"({PRECISE} 61)", once) + rule(search(), when="(game-time >= 1)")}
        for name, body in bodies.items():
            with self.subTest(name):
                w, ai = self.fixture(body)
                ai(w.observe(1))
                w.advance(until=2)
                view = w.observe(1)
                fork = HostController.__deepcopy__(ai, {})
                for copy in (ai, fork):
                    with self.assertRaises(ScriptError) as caught:
                        copy(view)
                    self.assertEqual(caught.exception.reason, REASON)
                # A plain target has the same meaning in every scan.
                w, ai = self.fixture(body.replace(PRECISE, PLAIN))
                ai(w.observe(1))
                w.advance(until=2)
                ai(w.observe(1))
                self.assertEqual(ai.goals[73], 1)

    def test_a_producer_in_the_same_scan_renews_it(self):
        w, ai = self.fixture(rule(HERE, "(up-copy-point 80 61)") + rule(f"({PRECISE} 80)", search()))
        for _ in range(4):
            ai(w.observe(1))
            self.assertEqual(ai.goals[73], 1)
            w.step()
        self.assertFalse(ai.state.approximations)

    def test_persistent_state_has_no_new_parts(self):
        self.assertEqual([f.name for f in fields(State)], [
            "seat", "xs", "random", "trace", "goals", "strategic", "timers", "disabled", "counters",
            "approximations", "memory", "roll", "ms", "passes"])
        proven = rule(HERE, f"({PRECISE} 61)", search())
        strict = self.accepts(proven)
        self.assertIs(type(strict.goals), dict)
        self.assertIs(strict.state.memory["unchecked_point"], True)
        w, loose = self.fixture(proven, allow_approximate=True)
        loose(w.observe(1))
        self.assertEqual(host_restart.machine_digest(loose), host_restart.machine_digest(strict))
        self.assertNotIn("tiles", strict.state.memory)

    def test_diagnostics_still_name_an_unknown_center(self):
        w, ai = self.fixture(rule("(set-goal 61 10) (set-goal 62 8)", f"({PRECISE} 61)", search()),
                             allow_approximate=True)
        ai(w.observe(1))
        self.assertEqual((ai.goals[73], ai.approximation_counts), (1, {REASON: 1}))

    def test_native_register_writes_withdraw_the_source_as_well(self):
        """The library lists every goal it wrote, also one that got its old value again."""
        for slot, kept in ((61, False), (62, False), (63, True)):
            with self.subTest(slot=slot):
                frame = SimpleNamespace(tiles={61: (0, 10), 62: (1, 8)}, xs_calls=0,
                                        state=SimpleNamespace(roll=0, xs=None))
                session = object.__new__(native._Session)
                session.frame, session.program = frame, SimpleNamespace(names=[])
                session.ai = SimpleNamespace(_stats=dict(rules_native=0, xs_calls_native=0))
                session.goals = native._Bank({61: 10, 62: 8, 63: 5}, 16001, -1)
                value = session.goals[slot]
                session._apply([0, 0, 0, 0, 0, 0, -1, 0, 0, 1, 2, slot, value], {})
                self.assertEqual({61, 62} <= frame.tiles.keys(), kept)

    @skipUnless(LIBRARY, "set SIM_NATIVE_AI_LIBRARY to a library built from this checkout")
    def test_native_scans_reach_the_same_verdicts(self):
        for step, known in (("(set-goal 60 10)", True), ("(set-goal 61 10)", False),
                            ("(up-modify-goal 62 c:+ 0)", False), ('(xs-script-call "Touch")', False)):
            with self.subTest(step), native.use_native_ai(LIBRARY, minimum=1) as library:
                body = rule(HERE) + rule(step) + rule(f"({PRECISE} 61)", search())
                (self.accepts if known else self.refuses)(body, xs=XS)
                self.assertGreater(library.report()["rules_native"], 0)


# Every scan finds the resources next to the own town center through a proven tile.
MATCH = rule("(up-full-reset-search) (up-get-point position-self 61) (up-copy-point 63 61)",
             f"({PRECISE} 63)", search(12), "(up-modify-goal 75 c:+ 1)")
END = 24


def make(per=MATCH):
    package = Package(MappingSource({"self.per": per.encode()}), "self.per")
    return ScriptMatch(Match(limit_s=2000), {1: package, 2: package}, seed=3)


def follow(match, until):
    rows = []
    while match.turn.tick < until:
        match.step(ticks=min(match.interval, until-match.turn.tick))
        rows.append([match.turn.tick, match._game.checksum, *(
            [host_restart.machine_digest(ai), ai.goals[73], sorted(ai.state.approximations)]
            for ai in (match._policy(k).ai for k in sorted(match._scripts)))])
    return rows


def child(folder, snapshot, restart):
    """Entry point of the new interpreter. Writes one JSON line."""
    folder = Path(folder)
    print(json.dumps([follow(module.load(make(), folder / name, expected=expected), END)
                      for module, name, expected in ((host_snapshot, "snapshot", snapshot),
                                                     (host_restart, "restart", restart))]))


class RestoreTests(TestCase):
    def test_forks_snapshots_and_a_new_process_continue_alike(self):
        match = make().fork()
        follow(match, END//2)
        self.assertGreater(match._policy(1).ai.goals[73], 0)
        with TemporaryDirectory(prefix=".center-", dir=Path(__file__).parent) as folder:
            signatures = [module.save(match, Path(folder) / name)
                          for module, name in ((host_snapshot, "snapshot"), (host_restart, "restart"))]
            here = [follow(module.loads(make(), module.dumps(match)), END)
                    for module in (host_snapshot, host_restart)]
            env = {k: os.environ[k] for k in ("SYSTEMROOT",) if k in os.environ} | {"PYTHONHASHSEED": "7"}
            code = "import sys; from sim.tests.test_host_search_center import child; child(*sys.argv[1:])"
            run = subprocess.run([sys.executable, "-B", "-S", "-c", code, folder, *signatures], cwd=ROOT,
                                 env=env, text=True, capture_output=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr)
        fork = follow(match.fork(), END)
        expected = follow(match, END)
        self.assertTrue(all(row[2][2] == row[3][2] == [] for row in expected))
        for rows in (fork, *here, *json.loads(run.stdout)):
            self.assertEqual(rows, expected)

    def test_both_seats_search_from_a_kept_copy(self):
        kept = (rule("(up-full-reset-search) (up-get-point position-self 61)") + rule("(up-copy-point 80 61)")
                + rule("(up-get-point position-center 90)", "(up-lerp-tiles 90 61 c: 5)", "(up-add-point 61 90 c: 1)")
                + rule("{}", f"({PRECISE} 80)", search(12)))
        match = make(kept.format("(do-nothing)")).fork()
        follow(match, 4)
        for seat in (1, 2):
            ai = match._policy(seat).ai
            self.assertGreater(ai.goals[73], 0)
            self.assertFalse(ai.state.approximations)
        with self.assertRaisesRegex(ScriptError, REASON):
            make(kept.format("(up-modify-goal 80 c:+ 0)")).fork().step()

    def test_the_match_depends_on_the_proof(self):
        for source in ("(up-modify-goal 61 c:+ 0)", "(up-add-point 61 61 c: 0)"):
            with self.subTest(source), self.assertRaisesRegex(ScriptError, REASON):
                make(MATCH.replace("(up-copy-point 63 61)", source+"(up-copy-point 63 61)")).fork().step()
