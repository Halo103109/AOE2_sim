"""The PER load condition, runtime fact and XS context must describe the same seat."""
from copy import deepcopy
from unittest import TestCase

from sim.match import Match
from sim.per import host_snapshot
from sim.per.host import inspect
from sim.per.host_loader import load
from sim.per.host_match import Package, ScriptMatch
from sim.per.host_vm import Machine
from sim.per.language import ScriptError
from sim.per.sources import MappingSource
from sim.studio.packages import DIFFICULTY_SYMBOLS

PER = b"""
(include "u.xs")
#load-if-defined DIFFICULTY-EASY
(defrule (difficulty == easy) => (set-goal 91 3))
#end-if
#load-if-defined DIFFICULTY-MODERATE
(defrule (difficulty == moderate) => (set-goal 91 2))
#end-if
(defrule (true) => (xs-script-call "Measure"))
"""
XS = b"""
const int base = cDifficultyEasy;
int readLevel(){return(xsGetDifficulty());}
void Measure(){
    xsSetGoal(92, readLevel());
    xsSetGoal(93, base);
    xsSetGoal(94, cDifficultyModerate);
}
"""


def source(xs=XS, *, per=PER):
    return MappingSource({"root.per": per, "u.xs": xs})


def direct(levels, xs=XS):
    header = b'(include "u.xs") (defrule (true) => (xs-script-call "Measure"))'
    return load(source(xs, per=header), "root.per", defines=levels)


def game(left="standard", right="moderate"):
    packages = {k: Package(source(), "root.per", defines=(DIFFICULTY_SYMBOLS[level],))
                for k, level in enumerate((left, right), 1)}
    return ScriptMatch(Match(), packages)


class DifficultyInputs(TestCase):
    def test_seat_local_per_to_xs_and_restore(self):
        current = game()
        for k in (1, 2):
            self.assertEqual(current.preflight(k)["gaps"], [])
        current.run(2)
        raw = host_snapshot.dumps(current)
        with self.assertRaises(ValueError):
            host_snapshot.loads(game("moderate", "standard"), raw)
        restored = host_snapshot.loads(game(), raw)
        for run in (current, restored):
            run.run(4)
            for k, value in ((1, 3), (2, 2)):
                self.assertEqual(run._policy(k).ai.goals, {91: value, 92: value, 93: 3, 94: 2})
        self.assertEqual(host_snapshot.dumps(current), host_snapshot.dumps(restored))

    def test_unknown_ambiguous_or_missing_level_never_becomes_a_game_mode(self):
        for levels in (("difficulty-standard",), ("difficulty-easy", "difficulty-moderate"),
                       ("difficulty-random-map",), ()):
            with self.subTest(levels=levels):
                m = Machine(direct(levels))
                with self.assertRaisesRegex(ScriptError, "difficulty"):
                    m.scan(0)
                self.assertEqual((m.state.goals, m.state.passes), ({}, 0))
        raw = MappingSource({"p": b"(defrule (difficulty == hardest) => (set-goal 1 1))"})
        with self.assertRaisesRegex(ScriptError, "difficulty"):
            ScriptMatch(Match(), {1: Package(raw, "p", defines=("difficulty-standard",))}, idle=(2,))

    def test_xs_constants_are_read_only_and_the_query_has_no_arguments(self):
        for bad in ("cDifficultyEasy = 4;", "xsGetDifficulty(2);", "xsSetGoal(1,cDifficultyStandard);"):
            xs = ("int count = 0; void Measure(){ count = 1; " + bad + "}").encode()
            p = direct(("difficulty-easy",), xs)
            if bad.startswith("xsGet"):
                self.assertIn("XS operand count", {g["reason"] for g in inspect(p)["gaps"]})
            m = Machine(p)
            with self.subTest(bad=bad), self.assertRaises(ScriptError):
                m.scan(0)
            self.assertEqual(m.state.xs.values["count"][1], 0)

    def test_level_is_an_input_to_the_call_not_a_global_or_a_new_xs_register(self):
        m = Machine(direct(("difficulty-easy",)))
        branch = deepcopy(m)
        self.assertEqual(branch.scan(0).goals[92], 3)
        self.assertEqual(m.state.goals, {})
        self.assertEqual(set(branch.state.xs.values), {"base"})
