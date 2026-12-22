from unittest import TestCase

from sim.match import Match
from sim.per.host_scenario import load_for_match, symbols
from sim.per.language import ScriptError
from sim.per.sources import MappingSource


class RosterTests(TestCase):
    def test_solo_branch_and_explicit_conditions(self):
        cfg = Match(cap=100)
        s = symbols(cfg, 1, civ="briton", defines=("conquest", "low-resources-start",
                    "arabia-map", "random-map", "tiny-map", "difficulty-extreme"))
        self.assertEqual(s, {"de-available", "de-game-age2", "up-available", "up-player-1",
                             "up-2-player-game", "up-1-player-team", "up-computer-enemy",
                             "population-cap-100", "dark-age-start", "briton-civ",
                             "arabia-map", "tiny-map", "random-map", "difficulty-extreme",
                             "conquest", "low-resources-start"})
        branch = b"""#load-if-defined UP-1-PLAYER-TEAM
(defrule (true) => (set-goal 10 1))
#else
(defrule (true) => (set-goal 10 2))
#end-if"""
        src = MappingSource({"p": branch})
        a = load_for_match(src, "p", cfg, 1)
        b = load_for_match(src, "p", Match(teams=(1, 1, 2, 2)), 1)
        self.assertEqual(a.rules[0].actions[0][-1], "1")
        self.assertEqual(b.rules[0].actions[0][-1], "2")
        self.assertNotEqual(a.digest, b.digest)

    def test_two_humans_vs_one_and_local_numbering(self):
        cfg = Match(teams=(3, 3, None), ages=(1, 2, 3), cap=250)
        s = symbols(cfg, 3, humans=(1, 2), numbers={2: 1, 3: 2, 1: 3})
        self.assertLessEqual({"up-1-player-team", "up-3-player-game", "up-player-1",
                              "up-human-in-game", "up-human-enemy", "up-team-disadvantage",
                              "up-multiple-enemies", "castle-age-start", "population-cap-extended"}, s)
        self.assertTrue(s.isdisjoint({"up-computer-enemy", "up-ally-in-game", "up-human-ally"}))

    def test_ffa_and_asymmetric_teams(self):
        s = symbols(Match(teams=(None,)*8), 6)
        self.assertLessEqual({"up-1-player-team", "up-8-player-game", "up-multiple-enemies"}, s)
        self.assertNotIn("up-ally-in-game", s)
        cfg = Match(teams=(1, 1, 2, 2), civs=("britons", "franks", "huns", "mayans"))
        s = symbols(cfg, 1, humans=(2, 3))
        self.assertLessEqual({"up-human-ally", "up-ally-in-game", "up-computer-enemy",
                              "up-human-enemy", "briton-civ", "up-frankish-civ-ally",
                              "up-mayan-civ-enemy"}, s)
        self.assertNotIn("up-team-disadvantage", s)

    def test_probe_keeps_extended_cap_and_civilization_and_rejects_wrong_seat(self):
        from sim.per.host_probe import probe
        from sim.per.host_controller import for_match
        cfg = Match(cap=300)
        p = load_for_match(MappingSource({"p": b"(defrule (true) => (do-nothing))"}),
                           "p", cfg, 1, civ="briton")
        self.assertTrue(probe(p, config=cfg, civ="briton", reverse=True)["ok"])
        faction = Match(cap=300, civs=("britons", ""))
        self.assertEqual(for_match(p, faction, 1, civ="briton").seat.civ, "britons")
        with self.assertRaisesRegex(ScriptError, "contradicts"):
            probe(p, config=cfg, seat=2)
        with self.assertRaisesRegex(ScriptError, "contradicts"):
            probe(p, config=cfg, humans=(2,))
        with self.assertRaisesRegex(ScriptError, "contradicts"):
            probe(p, config=Match(cap=150))
        with self.assertRaisesRegex(ScriptError, "civilization"):
            for_match(p, faction, 1, civ="teutonic")

    def test_contradictions_fail_before_reading_input(self):
        cfg = Match(teams=(1, 1, 2))
        for kw in ({"defines": ["up-1-player-team"]}, {"defines": ["population-cap-150"]},
                   {"defines": ["difficulty-hard", "difficulty-extreme"]},
                   {"defines": ["castle-age-start"]}, {"humans": [1]},
                   {"numbers": {1: 1, 2: 3}}, {"humans": [9]},
                   {"defines": ["up-hun-civ-ally"]}, {"humans": [True]}):
            with self.subTest(kw=kw), self.assertRaises(ScriptError):
                load_for_match(MappingSource({}), "unread", cfg, 1, **kw)
