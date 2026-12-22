from unittest import TestCase

from sim import Grid, Slot, World
from sim.match import Match
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.host_scenario import load_for_match
from sim.per.language import ScriptError
from sim.per.sources import MappingSource


class MapFacts(TestCase):
    def run_facts(self, text, declarations, *, approximate=False):
        src = MappingSource({"probe": text.encode()})
        p = load_for_match(src, "probe", Match(teams=(3, 3, None)), 3, humans=(1, 2), defines=declarations)
        grid = Grid.plain(42, 36)
        world = World(grid, [Slot(1, team=3), Slot(2, team=3), Slot(3)])
        seat = Seat(3, grid.rows, {1: (7, 7), 2: (15, 7), 3: (33, 26)})
        for owner, pos in enumerate(((7, 7), (15, 7), (33, 26)), 1):
            world.spawn(owner, "town_center", pos)
        ai = HostController(p, seat, rules=world.rules, allow_approximate=approximate)
        ai(world.observe(3))
        return ai

    def test_name_integer_alias_and_conditions_match_one_scenario(self):
        ai = self.run_facts("""
        (defconst gl-type 9)
        #load-if-defined ARABIA-MAP
        (defrule (map-type arabia) (map-type gl-type) (map-size tiny) (map-size tiny-map)
                 (map-size 120) (game-type == random-map) (victory-condition conquest)
                 => (set-goal 51 1))
        #end-if
        (defrule (map-type 120) => (set-goal 52 1))
        (defrule (map-size 9) => (set-goal 53 1))
        (defrule (map-type 0) => (set-goal 54 1))
        (defrule (map-type arena) => (set-goal 55 1))
        (defrule (map-size small) => (set-goal 56 1))
        (defrule (map-size 0) => (set-goal 57 1))
        """, ["arabia-map", "tiny-map", "random-map", "land-map", "conquest"])
        self.assertEqual(ai.goals.get(51), 1)
        self.assertFalse(any(k in ai.goals for k in range(52, 58)))
        self.assertFalse(ai.state.approximations)

    def test_numeric_collision_normal_and_stranded_is_scoped(self):
        ai = self.run_facts("""
        (defrule (map-type stranded) (map-type 200) (map-size 144) => (set-goal 41 1))
        (defrule (map-size 200) => (set-goal 42 1))
        """, ["stranded-map", "small-map"])
        self.assertEqual(ai.goals.get(41), 1)
        self.assertNotIn(42, ai.goals)
        ai = self.run_facts("""
        (defrule (map-type 200) => (set-goal 41 1))
        (defrule (map-type black-forest) (map-size 200) => (set-goal 42 1))
        """, ["normal-map", "black-forest-map"])
        self.assertNotIn(41, ai.goals)
        self.assertEqual(ai.goals.get(42), 1)

    def test_huge_and_giant_names_are_distinct(self):
        text = """(defrule (map-size huge-map) (map-size giant) => (set-goal 45 240))
        (defrule (map-size giant-map) => (set-goal 45 252))"""
        for tag, expected in (("huge-map", 240), ("giant-map", 252)):
            self.assertEqual(self.run_facts(text, [tag]).goals[45], expected)

    def test_oldest_center_replacement_and_no_living_centers(self):
        from dataclasses import replace
        from sim.tests.test_host_vm import script
        grid = Grid.plain(40, 31)
        w = World(grid, [Slot(1), Slot(2)])
        older = w.spawn(1, "town_center", (6, 8))
        newer = w.spawn(1, "town_center", (33, 25))
        w.spawn(2, "town_center", (30, 10))
        ai = HostController(script("""(defrule (true) =>
            (up-get-point position-self 41) (up-get-point position-corner 43)
            (up-get-point position-opposite 45) (up-get-point position-border 47)
            (up-get-point position-flank 49) (up-get-point position-map-size 51))"""),
            Seat(1, grid.rows, {1: (6, 8), 2: (30, 10)}), rules=w.rules)
        base = w.observe(1)
        def read(tick, keep):
            ai(replace(base, tick=tick, own=tuple(u for u in reversed(base.own) if u.id in keep)))
            return [(ai.goals[i], ai.goals[i+1]) for i in range(41, 52, 2)]
        self.assertEqual(read(0, (older, newer)), [(6, 8), (0, 0), (33, 22), (0, 8), (33, 22), (40, 31)])
        self.assertEqual(read(1, (newer,)), [(33, 25), (39, 30), (6, 5), (33, 30), (6, 5), (40, 31)])
        self.assertEqual(read(2, ()), [(33, 25)] + [(-1, -1)] * 4 + [(40, 31)])

    def test_distinguish_target_and_focus_using_only_known_buildings(self):
        from dataclasses import replace
        from sim.model import Contact
        from sim.tests.test_host_vm import script
        grid = Grid.plain(46, 36)
        w = World(grid, [Slot(1), Slot(2), Slot(3)])
        w.spawn(1, "town_center", (7, 8))
        w.spawn(2, "town_center", (30, 28))
        w.spawn(3, "town_center", (36, 10))
        ai = HostController(script("""(defrule (true) =>
            (set-strategic-number sn-target-player-number 2)
            (set-strategic-number sn-focus-player-number 3)
            (up-get-point position-target 41) (up-get-point position-focus 43))"""),
            Seat(1, grid.rows, {1: (7, 8), 2: (30, 28), 3: (36, 10)}), rules=w.rules)
        base = w.observe(1)
        ai(base)
        self.assertEqual([ai.goals[i] for i in range(41, 45)], [-1] * 4)
        contacts = (Contact(10, 2, "town_center", (30, 28), 100, 1, True),
                    Contact(11, 2, "wall", (9.5, 8.5), 100, 1, True),
                    Contact(12, 2, "militia", (8.5, 8.5), 40, 1, True),
                    Contact(13, 2, "barracks", (16.5, 12.5), 100, 1, True))
        memory = (Contact(14, 3, "house", (20, 9), 100, 0, True),)
        ai(replace(base, tick=1, visible=contacts, memory=memory))
        self.assertEqual([ai.goals[i] for i in range(41, 45)], [16, 12, 20, 9])
        ai(replace(base, tick=2, visible=contacts[:3]))
        self.assertEqual([ai.goals[i] for i in range(41, 45)], [30, 28, -1, -1])

    def test_unsupported_names_missing_presets_and_conflicts(self):
        for query, defs in (("map-type arabia", ["tiny-map", "random-map", "unknown-map"]),
                            ("map-size tiny", ["islands-map"]), ("map-type junk", ["arena-map"])):
            text = f"(defrule ({query}) => (set-goal 41 1))"
            with self.assertRaisesRegex(ScriptError, "approximate service required"):
                self.run_facts(text, defs)
            ai = self.run_facts(text, defs, approximate=True)
            self.assertNotIn(41, ai.goals)
            self.assertTrue(any(s.startswith("map:") for s in ai.state.approximations))
        for tags in (("arabia-map", "archipelago-map"), ("tiny-map", "miniature-map"),
                     ("medium-map", "massive-map")):
            with self.assertRaisesRegex(ScriptError, "conflicting scenario"):
                load_for_match(MappingSource({}), "unread", Match(), 1, defines=tags)
