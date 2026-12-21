"""Unit tests for sim.blast_filter target category filtering and distance modes."""
from __future__ import annotations

from math import hypot, isinf, isnan
from types import SimpleNamespace
import unittest

from sim.battlefield import _aim_distance
from sim.blast_filter import (
    DISTANCE_MODES,
    SPECIAL_GROUPS,
    allows,
    center_or_edge,
    validate_groups,
)
from sim.rules import Rules, Spec


class _StrSubclass(str):
    pass


class ValidateGroupsTests(unittest.TestCase):
    def test_missing_none_and_empty_return_empty_tuple(self):
        self.assertEqual(validate_groups(), ())
        self.assertEqual(validate_groups(None), ())
        self.assertEqual(validate_groups([]), ())
        self.assertEqual(validate_groups(()), ())
        self.assertIsInstance(validate_groups([]), tuple)

    def test_preserves_order_and_returns_immutable_tuple(self):
        raw = ["structures", "siege", "town_center", "water"]
        out = validate_groups(raw)
        self.assertEqual(out, ("structures", "siege", "town_center", "water"))
        self.assertIsInstance(out, tuple)
        raw.append("mobile")
        self.assertEqual(out, ("structures", "siege", "town_center", "water"))
        self.assertEqual(
            validate_groups(("cavalry", "infantry")),
            ("cavalry", "infantry"),
        )

    def test_rejects_duplicates(self):
        cases = (
            ["structures", "structures"],
            ["building", "siege", "building"],
            ("land", "water", "land"),
        )
        for bad in cases:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_groups(bad)

    def test_rejects_blank_and_whitespace_padded_entries(self):
        cases = (
            [""],
            [" "],
            ["   "],
            ["\t"],
            ["\n"],
            ["\r\n\t "],
            [" structures"],
            ["structures "],
            [" structures "],
            ["\tbuilding"],
            ["building\n"],
            ["siege", ""],
            ["siege", "  "],
        )
        for bad in cases:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_groups(bad)

    def test_rejects_wrong_container_and_element_types(self):
        bad_containers = (
            "structures",
            "",
            b"structures",
            {"structures"},
            frozenset(("structures",)),
            {"structures": True},
            0,
            1,
            1.5,
            True,
            False,
            (name for name in ("structures",)),
        )
        for bad in bad_containers:
            with self.subTest(container=bad), self.assertRaises(ValueError):
                validate_groups(bad)

        bad_elements = (
            [None],
            [1],
            [1.5],
            [True],
            [False],
            [b"structures"],
            [["structures"]],
            [{"group": "structures"}],
            [_StrSubclass("structures")],
        )
        for bad in bad_elements:
            with self.subTest(elements=bad), self.assertRaises(ValueError):
                validate_groups(bad)


class AllowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()
        cls.town_center = cls.rules.types["town_center"]
        cls.house = cls.rules.types["house"]
        cls.wall = cls.rules.types["wall"]
        cls.dock = cls.rules.types["dock"]
        cls.militia = cls.rules.types["militia"]
        cls.knight = cls.rules.types["knight"]
        cls.ram = cls.rules.types["ram"]
        cls.galley = cls.rules.types["galley"]
        cls.archer = cls.rules.types["archer"]

    def test_empty_or_none_groups_unrestricted(self):
        for spec in self.rules.types.values():
            with self.subTest(spec=spec.name):
                self.assertTrue(allows(spec, ()))
                self.assertTrue(allows(spec, None))

    def test_structures_and_mobile_special_tokens(self):
        structures = (self.town_center, self.house, self.wall, self.dock)
        mobiles = (self.militia, self.knight, self.ram, self.galley, self.archer)

        for spec in structures:
            with self.subTest(structure=spec.name):
                self.assertTrue(allows(spec, ("structures",)))
                self.assertFalse(allows(spec, ("mobile",)))

        for spec in mobiles:
            with self.subTest(mobile=spec.name):
                self.assertFalse(allows(spec, ("structures",)))
                self.assertTrue(allows(spec, ("mobile",)))

        # Custom building with non-"building" group still matches "structures"
        fort = Spec("fort", 1200, footprint=3, pop=0, group="fortification")
        self.assertTrue(allows(fort, ("structures",)))
        self.assertFalse(allows(fort, ("building",)))
        self.assertTrue(allows(fort, ("fortification",)))

    def test_water_and_land_special_tokens(self):
        self.assertTrue(allows(self.galley, ("water",)))
        self.assertFalse(allows(self.galley, ("land",)))
        self.assertTrue(allows(self.dock, ("water",)))
        self.assertFalse(allows(self.dock, ("land",)))

        self.assertTrue(allows(self.knight, ("land",)))
        self.assertFalse(allows(self.knight, ("water",)))
        self.assertTrue(allows(self.house, ("land",)))
        self.assertFalse(allows(self.house, ("water",)))

    def test_special_tokens_strictly_follow_rules_even_on_name_collisions(self):
        fake_struct = Spec("structures", 50, footprint=0, medium="land", group="structures")
        fake_mobile = Spec("mobile", 500, footprint=2, pop=0, medium="land", group="mobile")
        fake_water = Spec("water", 50, footprint=0, medium="land", group="water")
        fake_land = Spec("land", 50, footprint=0, medium="water", group="land")

        self.assertFalse(allows(fake_struct, ("structures",)))
        self.assertFalse(allows(fake_mobile, ("mobile",)))
        self.assertFalse(allows(fake_water, ("water",)))
        self.assertFalse(allows(fake_land, ("land",)))

    def test_group_and_name_matching_and_union_semantics(self):
        # Upgraded ram scenario: splash only against structures
        ram_splash = validate_groups(["structures"])
        self.assertTrue(allows(self.house, ram_splash))
        self.assertTrue(allows(self.dock, ram_splash))
        self.assertFalse(allows(self.militia, ram_splash))
        self.assertFalse(allows(self.ram, ram_splash))

        # Match by group or exact unit name (union / OR across tokens)
        mixed = validate_groups(["cavalry", "town_center", "ship"])
        self.assertTrue(allows(self.knight, mixed))
        self.assertTrue(allows(self.town_center, mixed))
        self.assertTrue(allows(self.galley, mixed))
        self.assertFalse(allows(self.house, mixed))
        self.assertFalse(allows(self.militia, mixed))
        self.assertFalse(allows(self.dock, mixed))

        # Match by unit name alone
        self.assertTrue(allows(self.ram, ("ram",)))
        self.assertFalse(allows(self.militia, ("ram",)))

        # Unrecognized token denies everything
        self.assertFalse(allows(self.knight, ("nonexistent_group",)))
        self.assertFalse(allows(self.house, ("nonexistent_group",)))

    def test_accepts_duck_typed_spec_and_rejects_invalid_inputs(self):
        stub = SimpleNamespace(name="boat", group="ship", footprint=0, medium="water")
        self.assertTrue(allows(stub, ("water",)))
        self.assertTrue(allows(stub, ("mobile",)))
        self.assertTrue(allows(stub, ("ship",)))
        self.assertTrue(allows(stub, ("boat",)))
        self.assertFalse(allows(stub, ("structures",)))

        bad_specs = (
            None,
            {},
            "knight",
            SimpleNamespace(name="x", group="g", footprint=0),  # missing medium
            SimpleNamespace(name=1, group="g", footprint=0, medium="land"),
            SimpleNamespace(name="x", group=None, footprint=0, medium="land"),
            SimpleNamespace(name="x", group="g", footprint=-1, medium="land"),
            SimpleNamespace(name="x", group="g", footprint=True, medium="land"),
            SimpleNamespace(name="x", group="g", footprint=0, medium="air"),
        )
        for bad in bad_specs:
            with self.subTest(spec=bad), self.assertRaises(ValueError):
                allows(bad, ("land",))

        for bad_groups in ("structures", 123, {"structures"}, ("structures", "structures"), ("",)):
            with self.subTest(groups=bad_groups), self.assertRaises(ValueError):
                allows(self.knight, bad_groups)


class CenterOrEdgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def test_square_structure_edge_and_center(self):
        tc = self.rules.types["town_center"]  # footprint=4 -> half=2.0
        pos = (10.0, 10.0)

        # Outside single edge (x only): dx=3.5, dy=1.0 -> edge = 3.5 - 2.0 = 1.5
        self.assertEqual(center_or_edge((13.5, 11.0), pos, tc, mode="edge"), 1.5)
        self.assertEqual(center_or_edge((13.5, 11.0), pos, tc, mode="center"), hypot(3.5, 1.0))

        # Outside corner: dx=5.0, dy=6.0 -> edge = hypot(3.0, 4.0) = 5.0
        self.assertEqual(center_or_edge((15.0, 16.0), pos, tc, mode="edge"), 5.0)
        self.assertEqual(center_or_edge((15.0, 16.0), pos, tc, mode="center"), hypot(5.0, 6.0))

        # On edge and on corner -> edge=0.0, center > 0
        self.assertEqual(center_or_edge((12.0, 10.0), pos, tc, mode="edge"), 0.0)
        self.assertEqual(center_or_edge((12.0, 10.0), pos, tc, mode="center"), 2.0)
        self.assertEqual(center_or_edge((12.0, 12.0), pos, tc, mode="edge"), 0.0)
        self.assertEqual(center_or_edge((12.0, 12.0), pos, tc, mode="center"), hypot(2.0, 2.0))

        # Strictly inside square -> edge=0.0, center > 0
        self.assertEqual(center_or_edge((11.25, 9.5), pos, tc, mode="edge"), 0.0)
        self.assertEqual(center_or_edge((11.25, 9.5), pos, tc, mode="center"), hypot(1.25, 0.5))

        # Footprint takes precedence over spec.radius (default radius=0.25)
        odd_wall = Spec("wall_custom", 500, footprint=1, radius=0.9, pop=0, group="building")
        self.assertEqual(center_or_edge((12.5, 10.0), pos, odd_wall, mode="edge"), 2.0)

    def test_circle_mobile_edge_and_center(self):
        ram = self.rules.types["ram"]        # footprint=0, radius=0.45
        militia = self.rules.types["militia"]  # footprint=0, radius=0.25
        pos = (4.0, 6.0)

        # Outside circle: dx=3.0, dy=4.0 -> center=5.0, edge=5.0 - 0.45
        self.assertEqual(center_or_edge((7.0, 10.0), pos, ram, mode="center"), 5.0)
        self.assertEqual(center_or_edge((7.0, 10.0), pos, ram, mode="edge"), 5.0 - 0.45)

        # Exact dyadic circumference (radius=0.25) -> edge=0.0, center=0.25
        self.assertEqual(center_or_edge((4.25, 6.0), pos, militia, mode="edge"), 0.0)
        self.assertEqual(center_or_edge((4.25, 6.0), pos, militia, mode="center"), 0.25)

        # Non-dyadic circumference (radius=0.45) preserves exact _aim_distance rounding
        ram_unit = SimpleNamespace(x=pos[0], y=pos[1])
        self.assertEqual(
            center_or_edge((4.45, 6.0), pos, ram, mode="edge"),
            _aim_distance((4.45, 6.0), ram_unit, ram),
        )
        self.assertAlmostEqual(center_or_edge((4.45, 6.0), pos, ram, mode="edge"), 0.0, places=15)
        self.assertEqual(center_or_edge((4.45, 6.0), pos, ram, mode="center"), abs(4.0 - 4.45))

        # Inside circle -> edge=0.0, center=abs(4.0 - 4.2)
        self.assertEqual(center_or_edge((4.2, 6.0), pos, ram, mode="edge"), 0.0)
        self.assertEqual(center_or_edge((4.2, 6.0), pos, ram, mode="center"), abs(4.0 - 4.2))

    def test_degenerate_cases(self):
        point_spec = Spec("point", 10, footprint=0, radius=0.0)
        square_spec = self.rules.types["house"]
        circle_spec = self.rules.types["knight"]

        # Zero-size target: edge and center agree identically
        for aim, pos in (
            ((0.0, 0.0), (0.0, 0.0)),
            ((1.1, 2.2), (4.3, -5.7)),
            ((-100, 250), (300, -50)),
        ):
            edge_d = center_or_edge(aim, pos, point_spec, mode="edge")
            center_d = center_or_edge(aim, pos, point_spec, mode="center")
            self.assertIs(type(edge_d), float)
            self.assertIs(type(center_d), float)
            self.assertEqual(edge_d, center_d)

        # Coincident aim and position -> 0.0 for all shapes and modes
        for spec in (point_spec, square_spec, circle_spec):
            for mode in DISTANCE_MODES:
                d = center_or_edge((5.5, -3.25), (5.5, -3.25), spec, mode=mode)
                self.assertEqual(d, 0.0)
                self.assertIs(type(d), float)

        # Accepts list coordinates and negative coordinates
        self.assertEqual(center_or_edge([-1.0, -2.0], [2.0, 2.0], point_spec), 5.0)

        # Extreme finite coordinates stay finite via math.hypot
        large = center_or_edge((0.0, 0.0), (1e154, 1e154), point_spec, mode="center")
        self.assertFalse(isinf(large) or isnan(large))

    def test_edge_mode_matches_battlefield_aim_distance_bit_for_bit(self):
        specs = (
            self.rules.types["town_center"],  # even footprint 4
            self.rules.types["barracks"],     # odd footprint 3
            self.rules.types["wall"],         # footprint 1
            self.rules.types["knight"],       # circle r=0.38
            self.rules.types["ram"],          # circle r=0.45
            self.rules.types["militia"],      # circle r=0.25
            Spec("point", 10, footprint=0, radius=0.0),
        )
        pairs = (
            ((0.0, 0.0), (0.0, 0.0)),
            ((0.1, 0.2), (0.3, 0.7)),
            ((1.3333333333333333, 2.6666666666666665), (5.1, 4.9)),
            ((10.0, 10.0), (12.0, 10.0)),
            ((10.0, 10.0), (12.0000000001, 12.0000000001)),
            ((-3.7, 8.9), (4.1, -2.3)),
            ((100.123456789, 200.987654321), (101.555555555, 199.444444444)),
            ((7, 11), (10, 15)),
        )
        for spec in specs:
            for aim, pos in pairs:
                unit = SimpleNamespace(x=pos[0], y=pos[1])
                expected = _aim_distance(aim, unit, spec)
                actual = center_or_edge(aim, pos, spec)
                actual_explicit = center_or_edge(aim, pos, spec, mode="edge")
                with self.subTest(spec=spec.name, aim=aim, pos=pos):
                    self.assertEqual(actual, expected)
                    self.assertEqual(actual_explicit, expected)
                    self.assertIs(type(actual), float)

    def test_mode_is_keyword_only_and_invalid_inputs_rejected(self):
        knight = self.rules.types["knight"]

        with self.assertRaises(TypeError):
            center_or_edge((0.0, 0.0), (1.0, 1.0), knight, "center")

        for bad_mode in ("", "EDGE", "Center", "radius", None, 0, True):
            with self.subTest(mode=bad_mode), self.assertRaises(ValueError):
                center_or_edge((0.0, 0.0), (1.0, 1.0), knight, mode=bad_mode)

        bad_points = (
            None,
            1.0,
            "12",
            (),
            (1.0,),
            (1.0, 2.0, 3.0),
            {"x": 1.0, "y": 2.0},
            (float("nan"), 0.0),
            (0.0, float("inf")),
            (float("-inf"), 0.0),
            (True, 0.0),
            (0.0, False),
            ("0.0", 0.0),
        )
        for bad in bad_points:
            with self.subTest(bad_aim=bad), self.assertRaises(ValueError):
                center_or_edge(bad, (0.0, 0.0), knight)
            with self.subTest(bad_pos=bad), self.assertRaises(ValueError):
                center_or_edge((0.0, 0.0), bad, knight)

        bad_specs = (
            None,
            {},
            SimpleNamespace(footprint=0),  # missing radius
            SimpleNamespace(radius=0.5),   # missing footprint
            SimpleNamespace(footprint=-1, radius=0.5),
            SimpleNamespace(footprint=True, radius=0.5),
            SimpleNamespace(footprint=0, radius=-0.1),
            SimpleNamespace(footprint=0, radius=False),
            SimpleNamespace(footprint=0, radius=float("nan")),
            SimpleNamespace(footprint=float("inf"), radius=0.0),
        )
        for bad in bad_specs:
            with self.subTest(spec=bad), self.assertRaises(ValueError):
                center_or_edge((0.0, 0.0), (1.0, 1.0), bad, mode="edge")
            with self.subTest(spec=bad, mode="center"), self.assertRaises(ValueError):
                center_or_edge((0.0, 0.0), (1.0, 1.0), bad, mode="center")


class DeterminismAndConstantsTests(unittest.TestCase):
    def test_constants_and_replay_determinism(self):
        self.assertEqual(SPECIAL_GROUPS, ("structures", "mobile", "water", "land"))
        self.assertEqual(DISTANCE_MODES, ("edge", "center"))

        rules = Rules.load()
        groups = validate_groups(["structures", "siege"])
        snapshot1 = tuple(
            (
                name,
                allows(spec, groups),
                center_or_edge((3.25, 4.75), (6.5, 2.0), spec, mode="edge"),
                center_or_edge((3.25, 4.75), (6.5, 2.0), spec, mode="center"),
            )
            for name, spec in sorted(rules.types.items())
        )
        snapshot2 = tuple(
            (
                name,
                allows(spec, groups),
                center_or_edge((3.25, 4.75), (6.5, 2.0), spec, mode="edge"),
                center_or_edge((3.25, 4.75), (6.5, 2.0), spec, mode="center"),
            )
            for name, spec in sorted(rules.types.items())
        )
        self.assertEqual(snapshot1, snapshot2)


if __name__ == "__main__":
    unittest.main()
