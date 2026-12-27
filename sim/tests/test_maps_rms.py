"""RMS placement contract plus an opt-in public community script."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
from itertools import combinations
from math import dist, floor
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sim import converted
from sim.economy import audit
from sim.maps.library import Library
from sim.maps.projection import Issues, key
from sim.maps.rms import Builder, generate
from sim.maps.setup import create, tag_map
from sim.tests import studio_standin

LAND = b"""
<PLAYER_SETUP> ai_info_map_type ARABIA 0 0 0
<LAND_GENERATION> create_player_lands { base_size 6 }
"""
OBJECTS = b"""
<OBJECTS_GENERATION>
create_object TOWN_CENTER { set_place_for_every_player }
"""


class Scatter(unittest.TestCase):
    def setUp(self):
        self.enterContext(studio_standin.pinned())
        self.profile = studio_standin.profiles()["match"]
        self.worker = self.profile.options["worker"]
        cat = SimpleNamespace(objects={109: self.profile.options["base"], 83: self.worker},
                              rules=self.profile.rules, civilizations={})
        self.enterContext(patch.object(converted, "script_catalog", return_value=(cat, ())))

    def run_map(self, body, middle=b"", ok=True):
        doc = generate("groups.rms", LAND+middle+OBJECTS+body, self.profile, size=100)
        problems = [i for i in doc["issues"] if i["level"] == "block"]
        self.assertEqual(not problems, ok, problems)
        self.assertFalse(doc["trainingEligible"])
        self.assertEqual(doc["source"]["deSeedParity"], "not_verified")
        return doc

    def test_legacy_base_and_opt_in_total_land_differ_even_with_identical_seed(self):
        # Counts after the claim, leftover and boundary passes (not just the
        # declared quota). Real editor counts are checked in test_maps_layout.
        for setting, areas in ((b"number_of_tiles 100", (377, 230)), (b"land_percent 4", (566, 420)),
                               (b"number_of_tiles 10", (196, 162)), (b"number_of_tiles 0", (162, 162))):
            maps = []
            for setup, v in ((b"", 0), (b"behavior_version 0", 0),
                             (b"behavior_version 1", 1), (b"behavior_version 2", 2)):
                source = (b"<PLAYER_SETUP> " + setup + b" <LAND_GENERATION> "
                          b"create_player_lands { base_size 4 terrain_type DIRT " + setting + b" }")
                doc = generate("lands.rms", source + OBJECTS, self.profile, size=100, seed=1)
                self.assertTrue(doc["source"]["parsed"] and doc["source"]["generated"], doc["issues"])
                self.assertFalse(doc["trainingEligible"])
                self.assertEqual(doc["source"]["deSeedParity"], "not_verified")
                self.assertEqual(doc["source"]["behaviorVersion"], v)
                self.assertEqual(sum(row.count(6) for row in doc["terrainIds"]), areas[int(v > 0)])
                maps.append(doc)
            for key in ("terrainIds", "scenario", "starts"):
                self.assertEqual(maps[0][key], maps[1][key])
                self.assertEqual(maps[2][key], maps[3][key])

    def test_land_audit_does_not_guess_ambiguous_starting_positions(self):
        from copy import deepcopy
        from sim.maps.metrics import _land_at_reference_starts

        opts = dict(seed=771, size=100, players=2, teams=[0, 0])
        placed = OBJECTS.replace(b"every_player", b"every_player max_distance_to_players 0")
        ref = generate("land.rms", LAND+placed, self.profile, **opts)
        self.assertEqual(len(ref["starts"]), 2)

        def probe(ref, script=LAND+placed):
            return _land_at_reference_starts(self.profile, "land.rms", script, {}, opts, ref)

        self.assertEqual(probe(ref)["terrainIdChanged"], 0)
        self.assertEqual(probe(ref, LAND+OBJECTS)["reason"], "unspecified_centre")
        for coordinate in (-1, 3.5, 100):
            altered = deepcopy(ref)
            altered["scenario"]["units"][0]["pos"][0] = coordinate
            self.assertEqual(probe(altered), dict(measured=False, reason="ambiguous_reference"))
        multiple = deepcopy(ref)
        multiple["scenario"]["units"].append(deepcopy(multiple["scenario"]["units"][0]))
        self.assertEqual(probe(multiple)["reason"], "ambiguous_reference")
        overlapping = deepcopy(ref)
        actors = overlapping["scenario"]["units"]
        actors[0]["pos"] = actors[1]["pos"]
        self.assertEqual(probe(overlapping)["reason"], "invalid_reference_placement")

    def test_bad_behavior_version_or_redeclaration_must_block_the_script(self):
        for code in (b"3", b"-1", b"2 behavior_version 1", b"1 behavior_version 0", b"0 behavior_version 0", b"bad"):
            doc = self.run_map(b"", b"<PLAYER_SETUP> behavior_version " + code, ok=False)
            self.assertFalse(doc["source"]["parsed"] or doc["source"]["generated"])
            self.assertTrue(any("behavior_version" in i["message"] for i in doc["issues"]))

    def test_later_growth_respects_the_starting_square(self):
        # A large patch would otherwise consume the two specific starting areas.
        data = (b"<LAND_GENERATION> base_terrain FOREST "
                b"create_player_lands { terrain_type DIRT number_of_tiles 0 base_size 4 } "
                b"create_land { land_position 50 50 terrain_type GRASS base_size 2 land_percent 80 }")
        doc = generate("cores.rms", data + OBJECTS, self.profile, size=100)
        self.assertTrue(doc["source"]["generated"], doc["issues"])
        self.assertEqual(sum(row.count(6) for row in doc["terrainIds"]), 162)
        self.assertEqual(sum(row.count(0) for row in doc["terrainIds"]), 8120)
        for x, y in doc["starts"].values():
            self.assertTrue(all(doc["terrainIds"][j][i] == 6
                                for i in range(int(x)-4, int(x)+5) for j in range(int(y)-4, int(y)+5)))

    def test_square_enclosure_reserves_gates_and_wall_before_later_resources(self):
        catalog, _ = converted.script_catalog(self.profile)
        catalog.objects[117] = "wall"
        wall = (b"create_object STONE_WALL { set_place_for_every_player "
                b"min_distance_to_players 6 max_distance_to_players 7 actor_area 8 actor_area_radius 1 }")
        gold = (b" create_object 66 { set_place_for_every_player set_gaia_object_only number_of_objects 22 "
                b"min_distance_to_players 4 max_distance_to_players 9 avoid_actor_area 8 }")
        doc = self.run_map(wall + gold, ok=False)
        self.assertEqual(key(doc), key(self.run_map(wall + gold, ok=False)))
        self.assertTrue(doc["source"]["generated"])
        self.assertEqual(doc["source"]["wallEnclosurePreview"], 1)
        objects = doc["original"]["objects"]
        self.assertEqual(Counter(o["id"] for o in objects), {109: 2, 117: 56, 64: 4, 88: 4, 66: 44})
        self.assertTrue(all(o["size"] for o in doc["markers"]["gates"]))
        from sim.map import Grid
        used = set()
        for obj in objects:
            if obj["id"] in (64, 88, 117):
                dims = {64: (4, 1), 88: (1, 4), 117: (1, 1)}[obj["id"]]
                used.update(Grid.footprint(obj["pos"], dims))
        self.assertEqual(len(used), 88)
        for obj in objects:
            if obj["id"] == 66:
                x, y = map(floor, obj["pos"])
                self.assertGreater(min(max(abs(x-i), abs(y-j)) for i, j in used), 1)
        for option in (b"number_of_objects 2", b"min_distance_to_map_edge 1"):
            raw = wall.replace(b"}", option + b" }")
            unsupported = self.run_map(raw, ok=False)
            self.assertNotIn("wallEnclosurePreview", unsupported["source"])
            self.assertIn("rms_wall_line", {x["code"] for x in unsupported["issues"]})
        for raw in (wall + b" " + wall, wall.replace(b" 6 ", b" 88 ").replace(b" 7 ", b" 89 ")):
            blocked = self.run_map(raw, ok=False)
            self.assertFalse(blocked["source"]["generated"])
            self.assertNotIn("gates", blocked["markers"])
            self.assertTrue(any(i["code"] == "rms_generation" and "围墙" in i["message"]
                                for i in blocked["issues"]))

    def test_neutral_building_requires_explicit_owner_and_remains_preview_only(self):
        # The mock maps ID 70 to a known building; the public editor test checks
        # the actual DE wide and narrow footprints against the conversion.
        catalog, _ = converted.script_catalog(self.profile)
        catalog.objects[70] = self.profile.options["base"]
        text = b"create_object 70 { set_gaia_object_only number_of_objects 2 min_distance_to_players 8 }"
        doc = self.run_map(text, ok=False)
        self.assertTrue(doc["source"]["generated"])
        self.assertEqual(doc["source"]["neutralBuildingPreview"], 1)
        self.assertEqual({i["code"] for i in doc["issues"] if i["level"] == "block"}, {"object_70"})
        self.assertEqual([u["owner"] for u in doc["scenario"]["units"]], [1, 2])
        self.assertEqual([o["owner"] for o in doc["original"]["objects"] if o["id"] == 70], [0, 0])
        self.assertEqual(len(doc["markers"]["neutralBuildings"]), 2)
        self.assertTrue(all(o["capture"] is None for o in doc["markers"]["neutralBuildings"]))
        for attempt in (doc, {**doc, "issues": []}):
            with self.assertRaisesRegex(ValueError, "只能预览"):
                create(attempt, self.profile, seed=771, duration=30)
        for failed in (text.replace(b"set_gaia_object_only ", b""), text.replace(b"70 ", b"83 ")):
            self.assertFalse(self.run_map(failed, ok=False)["source"]["generated"])
        # A normal, owned house is still an actor and uses the original owner.
        normal = self.run_map(text.replace(b"set_gaia_object_only", b"set_place_for_every_player"))
        self.assertNotIn("neutralBuildings", normal["markers"])
        self.assertNotIn("neutralBuildingPreview", normal["source"])
        self.assertEqual(Counter(u["owner"] for u in normal["scenario"]["units"]), {1: 3, 2: 3})

    def test_global_land_geometry_is_blocked_for_a_match_even_when_generated(self):
        base = b"""<LAND_GENERATION> base_terrain GRASS
            create_land { terrain_type DIRT number_of_tiles 0 base_size 2 land_position 50 50 }
        """
        doc = generate("terrain.rms", base+b"<OBJECTS_GENERATION> create_object STONE { number_of_objects 3 }",
                       self.profile, size=60)
        self.assertTrue(doc["source"]["geometryOnly"])
        self.assertTrue(doc["source"]["generated"])
        self.assertFalse(doc["starts"] or doc["trainingEligible"])
        self.assertEqual({i["code"] for i in doc["issues"] if i["level"] == "block"},
                         {"missing_start", "geometry_only"})
        self.assertEqual(sum(r.count(6) for r in doc["terrainIds"]), 25)
        self.assertEqual(len(doc["scenario"]["nodes"]), 3)
        for needs_land in (b"<OBJECTS_GENERATION> create_object STONE { set_place_for_every_player }",
                           b"<OBJECTS_GENERATION> create_object STONE { min_distance_to_players 1 }",
                           b"<TERRAIN_GENERATION> create_terrain DIRT { set_avoid_player_start_areas }",
                           b"<CONNECTION_GENERATION> create_connect_all_players_land { replace_terrain 0 6 }",
                           b"create_land { assign_to_player 1 }"):
            result = generate("partial.rms", base+needs_land, self.profile, size=60)
            self.assertFalse(result["source"]["generated"], needs_land)
            self.assertIn("rms_generation", {i["code"] for i in result["issues"]})
        with TemporaryDirectory() as temp:
            card = Library(self.profile, temp).add("geometry.rms", base, size=60)
            self.assertTrue(card["blocked"])
            self.assertEqual(card["id"], key(generate("geometry.rms", base, self.profile, size=60)))

    def test_no_centres_does_not_invent_an_upper_bound(self):
        body = (b"<LAND_GENERATION> base_terrain WATER create_land { terrain_type WATER }"
                b"<OBJECTS_GENERATION> create_object GOLD { number_of_objects 1 }")
        doc = generate("empty.rms", body, self.profile, size=60)
        self.assertFalse(doc["source"]["generated"])
        failure = doc["source"]["placementFailure"]
        self.assertEqual(failure["scope"], "global")
        self.assertIsNone(failure["mapDistanceUpper"])

    def test_global_connections_keep_the_order_of_replacements(self):
        body = b"""<LAND_GENERATION> base_terrain GRASS
            create_land { terrain_type DIRT base_size 1 land_position 10 50 number_of_tiles 0 }
            create_land { terrain_type DIRT base_size 1 land_position 90 50 number_of_tiles 0 }
            <CONNECTION_GENERATION> create_connect_all_lands { default_terrain_size 0 0 """
        for options, expected in [(b"default_terrain_replacement ROAD replace_terrain DIRT DIRT", 6),
                                  (b"replace_terrain DIRT DIRT default_terrain_replacement ROAD", 24)]:
            doc = generate("join.rms", body+options+b" }", self.profile, size=60)
            self.assertTrue(doc["source"]["generated"], doc["issues"])
            self.assertFalse(doc["starts"])
            grid = doc["terrainIds"]
            self.assertEqual((grid[30][6], grid[30][30], grid[29][30]), (expected, 24, 0))
        fail = generate("join.rms", body+b"}", self.profile, size=60)
        self.assertFalse(fail["source"]["generated"])

    def test_connection_radius_and_empty_last_step(self):
        lands = b"""<LAND_GENERATION> base_terrain GRASS
            create_land { base_size 0 land_position 10 50 }
            create_land { base_size 0 land_position 90 50 }
            <CONNECTION_GENERATION> create_connect_all_lands { default_terrain_replacement ROAD """
        for spec, radius in ((b"", 1), (b"default_terrain_size 0 0", 0),
                             (b"default_terrain_size 2 0", 2), (b"terrain_size GRASS 3 0", 3)):
            doc = generate("r.rms", lands+spec+b" }", self.profile, size=60)
            self.assertTrue(doc["source"]["generated"], doc["issues"])
            self.assertEqual(doc["source"]["connectionVersion"], 3)
            self.assertFalse(doc["source"]["accumulateConnections"])
            ground = doc["terrainIds"]
            # The last step departs from x = 53. A radius of 0 draws a one-cell strip.
            self.assertEqual(sum(row[30] == 24 for row in ground), 2*radius+1)
            self.assertEqual(sum(r.count(24) for r in ground), (48+2*radius)*(2*radius+1))
            self.assertEqual(ground[30][54+radius], 0)
            self.assertEqual(ground[30+radius][53+radius], 24)
            self.assertEqual(key(doc), key(generate("r.rms", lands+spec+b" }", self.profile, size=60)))

    def test_connection_commands_only_stack_with_the_section_flag(self):
        land = b"""<LAND_GENERATION> base_terrain GRASS
            create_land { base_size 0 land_position 10 50 }
            create_land { base_size 0 land_position 90 50 }
            <CONNECTION_GENERATION> """
        one = b"create_connect_all_lands { replace_terrain GRASS ROAD default_terrain_size 1 0 } "
        two = b"create_connect_all_lands { replace_terrain ROAD SNOW default_terrain_size 0 0 } "
        flag = b"accumulate_connections "
        for mode, expected in ((b"", 24), (flag, 32)):
            doc = generate("layers.rms", land+mode+one+two, self.profile, size=60)
            self.assertTrue(doc["source"]["generated"], doc["issues"])
            self.assertEqual(doc["source"]["accumulateConnections"], bool(mode))
            self.assertEqual(doc["terrainIds"][30][30], expected)
            self.assertEqual(doc["terrainIds"][29][30], 24)
            local = two.replace(b"ROAD SNOW", b"GRASS SNOW")
            inverse = generate("layers.rms", land+mode+one+local, self.profile, size=60)
            self.assertEqual(inverse["terrainIds"][30][30], 24 if mode else 32)
        for option in (flag+flag+one, one+flag+two, one+b"accumulate_connection "):
            bad = generate("reject.rms", land+option, self.profile, size=60)
            self.assertFalse(bad["source"]["parsed"] or bad["source"]["generated"])
            self.assertTrue(any("accumulate_connection" in i["message"] for i in bad["issues"]))

    def test_nonpositive_terrain_costs_do_not_become_free_steps(self):
        text = b"""<LAND_GENERATION> base_terrain GRASS
            create_land { base_size 0 land_position 10 10 }
            create_land { base_size 0 land_position 90 90 }
            <CONNECTION_GENERATION>
            create_connect_all_lands { default_terrain_replacement ROAD terrain_cost GRASS """
        for value in (b"0", b"-1"):
            doc = generate("closed.rms", text+value+b" }", self.profile, size=60)
            self.assertTrue(doc["source"]["parsed"])
            self.assertTrue(doc["source"]["generated"])
            self.assertFalse(doc["trainingEligible"])
            self.assertEqual(doc["source"]["connections"], {"groups": 1, "routed": 0, "failed": 1})
            failure, = [x for x in doc["issues"] if x["code"] == "rms_no_route"]
            self.assertEqual(failure["level"], "block")
            self.assertIn("连接端点", failure["message"])
            self.assertIn("(6, 6) → (54, 54)", failure["examples"][0])
        good = generate("closed.rms", text+b"1 default_terrain_cost 0 }", self.profile, size=60)
        self.assertTrue(good["source"]["generated"])

    def test_diagonal_connection_costs_and_cliff_corners(self):
        from sim.maps.rms_connections import route

        tiles = [[0]*8 for _ in range(8)]
        charge = []

        def path(costs=None, blocked=()):
            return route(tiles, set(blocked), (0, 1), (6, 5), costs or {}, 1, charge.append)

        self.assertEqual(path(), [(0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (5, 5), (6, 5)])
        self.assertTrue(charge)
        self.assertNotEqual(path(blocked=[(1, 1)])[1], (1, 2))
        tiles[2][1] = 1
        for cost in (-3, 0, 1000):
            self.assertNotIn((1, 2), path({1: cost}))
        for y in range(8):
            tiles[y][3] = 1
        with self.assertRaisesRegex(ValueError, "没有可用连接"):
            path({1: 0})
        tiles[6][3] = 0
        self.assertIn((3, 6), path({1: 0}))
        with self.assertRaisesRegex(ValueError, "没有可用连接"):
            path({1: 0}, [(3, 6)])

    def test_connection_variance_can_skip_a_stroke_and_never_paints_cliffs(self):
        from sim.maps.rms_connections import paint_link

        ground = [[0]*6 for _ in range(6)]
        draws = iter([3, 3, 3, 3, 2, 2, 2, 2, 1, 1, 1, 1])

        def draw(size):
            self.assertEqual(size, 4)
            return next(draws)

        rng = SimpleNamespace(bounded=draw)
        paint_link(ground, ground, {(3, 1)}, [(0, 0), (1, 0), (2, 0), (3, 0)], {},
                   (0, 2), {}, 24, rng, lambda _: None)
        self.assertEqual(ground[0], [0, 24, 24, 24, 0, 0])
        self.assertEqual(ground[1], [0, 24, 24, 0, 0, 0])
        self.assertFalse(any(any(row) for row in ground[2:]))
        self.assertIsNone(next(draws, None))

    def test_fractional_connection_costs_keep_aliases_and_leave_other_rounding_alone(self):
        from sim.maps.rms_parser import Reader

        script = b"""#const FEE (1 / 5)
            <LAND_GENERATION> create_player_lands { base_size 3.2 }
            <CONNECTION_GENERATION>
            create_connect_land_zones -9 -8 {
                default_terrain_cost FEE terrain_cost FOREST 2.5 terrain_cost WATER (FEE * 3)
                replace_terrain LEAVES SHALLOW }
            #const FEE 27
        """
        problems = Issues()
        program = Reader("dec.rms", script, {}, 1, 2, 60, problems).parse()
        self.assertFalse(problems.output())
        land, block = program.blocks
        self.assertEqual(land.attributes["base_size"], 3)
        self.assertEqual(block.zones, (-9, -8))
        self.assertEqual(block.attributes["default_terrain_cost"], .2)
        self.assertEqual(block.repeat[0], ("terrain_cost", (10, 2.5)))
        self.assertAlmostEqual(block.repeat[1][1][1], .6)
        self.assertEqual(block.repeat[2], ("replace_terrain", (5, 4)))
        for spec in (b"terrain_cost GRASS inf", b"default_terrain_cost 1e5",
                     b"terrain_size DIRT 1.5 0", b"default_terrain_cost 1000001"):
            invalid = script.replace(b"default_terrain_cost FEE", spec)
            doc = generate("bad.rms", invalid, self.profile, size=60)
            self.assertFalse(doc["source"]["generated"])
        missing = script.replace(b"-9 -8", b"1")
        doc = generate("bad.rms", missing, self.profile, size=60)
        self.assertFalse(doc["source"]["parsed"])

    def test_route_can_depart_closed_terrain_and_budget_errors_are_fatal(self):
        from sim.maps.rms_connections import NoRoute, route

        tiles = [[0]*5 for _ in range(5)]
        tiles[0][0] = 14
        args = {14: 0}, 1, lambda _: None
        self.assertEqual(route(tiles, set(), (0, 0), (4, 4), *args)[1], (1, 1))
        with self.assertRaises(NoRoute):
            route(tiles, set(), (4, 4), (0, 0), *args)
        with self.assertRaises(NoRoute):
            route(tiles, {(0, 0)}, (0, 0), (4, 4), *args)
        script = b"""<LAND_GENERATION> create_player_lands { }
            <CONNECTION_GENERATION> create_connect_all_players_land { default_terrain_replacement ROAD }"""
        with patch("sim.maps.rms.route", side_effect=ValueError("budget exceeded")):
            doc = generate("budget.rms", script, self.profile, size=60)
            self.assertFalse(doc["source"]["generated"])
            self.assertIn("rms_generation", {i["code"] for i in doc["issues"]})

    def test_land_order_zone_pairs_allies_and_single_seats(self):
        from sim.maps.rms_connections import Land, networks

        centres = [(0, 7), (1, 6), (2, 5), (3, 4), (4, 3), (5, 2), (6, 1)]
        owners = [None, 3, 1, None, 4, 2, 5]
        zones = [8, -7, -9, 8, -6, -8, -5]
        lands = [Land(t, z, p) for t, z, p in zip(centres, zones, owners, strict=True)]
        teams = [2, 2, 1, 1, None]

        def groups(*names):
            blocks = [SimpleNamespace(name="create_connect_"+name, where="rms", zones=(8, -9))
                      for name in names]
            out = networks(blocks, lands, teams, Issues(), lambda _: None)
            return [[centres.index(p) for p in points] for _, points in out]

        self.assertEqual(groups("land_zones"), [[0, 3, 2]])
        self.assertEqual(groups("all_players_land"), [[1, 2, 4, 5, 6]])
        self.assertEqual(groups("all_lands"), groups("same_land_zones"))
        self.assertEqual(groups("teams_lands", "land_zones"), [[2, 5], [0, 3, 2], [1, 4], [6]])
        self.assertEqual(groups("to_nonplayer_land"),
                         [[0, 3], [0, 1, 3], [0, 2, 3], [0, 3, 4], [0, 3, 5], [0, 3, 6]])

    def test_unavailable_neutral_connection_order_always_blocks_play(self):
        text = b"""<LAND_GENERATION> create_player_lands { }
            create_land { land_position 50 50 }
            <CONNECTION_GENERATION> create_connect_to_nonplayer_land { default_terrain_replacement ROAD }
            create_connect_all_players_land { default_terrain_replacement ICE }
            create_connect_all_lands { default_terrain_replacement LEAVES }
            <OBJECTS_GENERATION> create_object TOWN_CENTER { set_place_for_every_player }"""
        doc = generate("overlap.rms", text, self.profile, size=60)
        self.assertTrue(doc["source"]["generated"])
        self.assertEqual(doc["source"]["connections"]["routed"], 2)
        conflicts = [i for i in doc["issues"] if i["code"] == "rms_connection_conflict"]
        self.assertEqual(len(conflicts), 2)
        self.assertTrue(all(i["level"] == "block" and i["examples"] for i in conflicts))
        with self.assertRaises(ValueError):
            create(doc, self.profile, seed=1, duration=30)

    def test_shore_stops_at_one_tile_and_preserves_fords_cliffs_and_custom_beaches(self):
        from sim.maps.rms_land import shore

        grid = [[0]*9 for _ in range(9)]
        grid[4][4] = 4
        grid[5][5] = 37
        grid[4][5] = 35
        masks = {(3, 3): [1, 0, 6], (8, 8): [1, 0, 6]}
        args = {(3, 4)}, {(3, 3): 51}, masks, lambda _: None
        self.assertEqual(shore(grid, *args), dict(filled=0, beaches=6))
        self.assertEqual(shore(grid, *args), dict(filled=0, beaches=0))
        self.assertEqual(grid[3][3:6], [51, 2, 2])
        self.assertEqual(grid[4][3:6], [0, 4, 37])
        self.assertEqual(grid[5][3:6], [2, 2, 37])
        self.assertEqual(len(masks), 1)
        self.assertEqual(masks[8, 8], [1, 0, 6])
        grid[4][3:6] = [1, 4, 1]
        grid[2][3:6] = [1, 6, 1]
        self.assertGreater(shore(grid, *args)["filled"], 0)
        self.assertEqual(grid[2][4], 1)
        self.assertEqual(grid[4][4], 4)

    def test_axial_bridge_can_preserve_the_side_of_a_new_bank(self):
        from sim.maps.rms_land import _base_corner

        tiles = [[0]*5 for _ in range(5)]
        # On the first scan a gap to the north-east can close vertically.
        north = (False, True, False, True, True, False, False, False)
        tiles[0][3] = 1
        self.assertFalse(_base_corner(tiles, 1, set(), 2, 2, north))
        self.assertTrue(_base_corner(tiles, 1, set(), 2, 1, north))
        tiles[0][3] = 0
        self.assertTrue(_base_corner(tiles, 1, set(), 2, 2, north))
        # Distinguish a bank extended in a previous sweep from original land.
        south = (False, False, True, False, True, True, True, False)
        self.assertTrue(_base_corner(tiles, 1, set(), 2, 2, south))
        self.assertFalse(_base_corner(tiles, 1, {(2, 3)}, 2, 2, south))
        # A horizontal pinch takes priority over the deferred corner.
        tiles[0][3] = 1
        self.assertTrue(_base_corner(tiles, 1, set(), 2, 2, (*north[:-1], True)))

    def test_shore_can_enclose_a_natural_beach_but_not_a_marked_ford(self):
        from sim.maps.rms_land import shore

        for kind, natural, result in ((2, True, 1), (4, True, 1), (2, False, 2), (4, False, 4),
                                      (37, True, 37), (51, True, 51)):
            with self.subTest(kind=kind, natural=natural):
                grid = [[1]*5 for _ in range(5)]
                grid[2][2] = kind
                shore(grid, set(), {}, {}, lambda _: None, natural=natural)
                self.assertEqual(grid[2][2], result)

    def test_fixed_conformity_preserves_core_shape_and_height(self):
        from sim.maps.rms_land import border_penalty

        self.assertEqual(border_penalty(20, 20, (10, 10, 50, 50), 60), 0)
        self.assertGreater(border_penalty(8, 30, (10, 10, 50, 50), 60),
                           border_penalty(9, 30, (10, 10, 50, 50), 60))
        prefix = b"""<LAND_GENERATION> base_terrain GRASS
            create_land { land_position 50 50 base_size 1 terrain_type DIRT
                          land_conformity 100 number_of_tiles 70 base_elevation 4 """
        # At this area the c3-conf100 editor exports have 9 circular tiles.
        for flag, width in ((b"", 81), (b"set_circular_base", 9)):
            doc = generate("core.rms", prefix + flag + b" }", self.profile, size=60)
            self.assertTrue(doc["source"]["generated"])
            self.assertEqual(doc["source"]["landBoundaryVersion"], 2)
            markers = {(x, y) for y, row in enumerate(doc["terrainIds"]) for x, t in enumerate(row) if t == 6}
            self.assertEqual(len(markers), width)
            raised = {(x, y) for y, row in enumerate(doc["scenario"]["map"]["heights"])
                      for x, z in enumerate(row) if z == 4}
            self.assertLessEqual(markers, raised)
            self.assertEqual(len(raised), 13 if flag else 81)
            self.assertFalse(doc["trainingEligible"])

    def test_unknown_range_fails_without_emitting_a_substitute(self):
        for field in (b"land_conformity 101", b"base_elevation 17", b"base_elevation -1",
                      b"border_fuzziness 101", b"base_size -1"):
            doc = generate("range.rms", b"<LAND_GENERATION> create_land { " + field + b" }",
                           self.profile, size=60)
            self.assertFalse(doc["source"]["generated"])
            self.assertIn("rms_generation", {i["code"] for i in doc["issues"]})

    def test_interleaved_expansion_preserves_both_initial_stamps(self):
        prefix = b"""<LAND_GENERATION> base_terrain GRASS
            create_land { base_size 1 land_position 40 50 number_of_tiles 120 terrain_type DESERT }"""
        later = b" create_land { base_size 0 land_position 60 50 number_of_tiles 1300 terrain_type DIRT }"
        before, after = [generate("grow.rms", src, self.profile, size=60)["terrainIds"]
                         for src in (prefix, prefix+later)]
        self.assertGreater(sum(row.count(14) for row in before), 100)
        # Blocks now take turns. Only the explicit starting square is a
        # reservation. The fringe of the first land competes for cells.
        self.assertTrue(all(after[y][x] == 14 for y in range(29, 32) for x in range(23, 26)))
        self.assertEqual(after[30][36], 6)
        self.assertEqual(sum(row.count(14) for row in after), 130)
        self.assertEqual(sum(row.count(6) for row in after), 1329)

    def test_route_paint_invalidates_only_replaced_overlays(self):
        from sim.maps.rms_connections import paint_link

        ground = [[0]*5 for _ in range(5)]
        ground[0][1] = 14
        masks = {(x, 0): [1, ground[0][x], 35] for x in range(5)}
        beaches = {q: 51 for q in masks}
        from sim.maps.rms_draws import MapRandom
        rng = MapRandom(4)
        paint_link(ground, ground, set(), [(x, 0) for x in range(5)], {}, (0, 0), {0: 24},
                   None, rng, lambda _: None, overlays=(masks, beaches))
        self.assertEqual(rng.draws, 16)
        self.assertEqual(ground[0], [24, 14, 24, 24, 0])
        self.assertEqual(set(masks), {(1, 0), (4, 0)})
        self.assertEqual(set(masks), set(beaches))

    def test_unverified_beach_id_never_becomes_the_default(self):
        text = b"""<LAND_GENERATION> base_terrain WATER create_land { terrain_type WATER }
            <TERRAIN_GENERATION> create_terrain GRASS { number_of_tiles 12 beach_terrain ROAD }"""
        doc = generate("unsupported.rms", text, self.profile, size=60)
        self.assertFalse(doc["source"]["generated"])
        self.assertIn("beach_terrain", next(i["message"] for i in doc["issues"] if i["code"] == "rms_generation"))

    def test_last_object_scale_and_half_counts(self):
        for flags, count in [(b"set_scaling_to_map_size set_scaling_to_player_number", 6),
                             (b"set_scaling_to_player_number set_scaling_to_map_size", 3)]:
            doc = self.run_map(b"create_object GOLD { number_of_objects (5 * 0.5) "+flags+b" }")
            self.assertEqual(len(doc["scenario"]["nodes"]), count)
            self.assertTrue({"rms_count_half", "rms_last_scaling"} <= {i["code"] for i in doc["issues"]})
        doc = self.run_map(b"create_object GOLD { number_of_groups 2.5 number_of_objects 3.5 "
                           b"set_loose_grouping group_placement_radius 5 }")
        self.assertEqual(len(doc["scenario"]["nodes"]), 12)
        for flagged in (b"number_of_groups -0.5", b"min_distance_to_players 1.5"):
            doc = self.run_map(b"create_object STONE { "+flagged+b" }", ok=False)
            self.assertIn("rms_rounding", {i["code"] for i in doc["issues"]})

    def test_actor_override_does_not_release_a_constrained_object(self):
        doc = self.run_map(b"create_object GOLD { override_actor_radius_if_required }", ok=False)
        self.assertFalse(doc["source"]["parsed"])
        doc = self.before_centres(b"create_actor_area 50 50 11 0 create_object GOLD { number_of_objects 2 "
                                  b"actor_area_to_place_in 11 override_actor_radius_if_required }", ok=False)
        self.assertFalse(doc["source"]["generated"])
        self.assertIn("rms_area_expansion", {i["code"] for i in doc["issues"]})

    def test_high_count_applies_only_to_elevation_patches(self):
        def maps(count):
            hills = (b"<ELEVATION_GENERATION> create_elevation 1 { number_of_tiles 1800 "
                     b"number_of_clumps "+count+b" }")
            return self.run_map(b"", hills)
        high = maps(b"9999")
        self.assertEqual(high["scenario"]["map"]["heights"], maps(b"999")["scenario"]["map"]["heights"])
        self.assertIn("rms_elevation_limit", {i["code"] for i in high["issues"]})
        terrain = b"<TERRAIN_GENERATION> create_terrain DIRT { number_of_clumps 9999 }"
        self.assertFalse(self.run_map(b"", terrain, ok=False)["source"]["generated"])

    def test_unresolved_object_does_not_become_a_numeric_id(self):
        for header, obj in [(b"", b"UNKNOWN"), (b"#const BAD (1 / 0)", b"BAD"), (b"", b"(3 / 0)")]:
            with self.subTest(obj=obj):
                row = self.run_map(b"create_object "+obj+b" { }", middle=header+b"\n", ok=False)
                errors = {v["code"] for v in row["issues"] if v["level"] == "block"}
                self.assertIn("rms_value", errors)
                self.assertNotIn("object_0", errors)
        literal = self.run_map(b"create_object 0 {}", ok=False)
        self.assertIn("object_0", {i["code"] for i in literal["issues"]})

    def test_expression_map_matches_integer_layout_and_fails_closed(self):
        start = b"create_object VILLAGER { set_place_for_every_player number_of_objects "
        plain = self.run_map(start + b"3 }")
        calc = self.run_map(start + b"(1 + 2) }")
        self.assertEqual(calc["source"]["expressions"], 1)
        self.assertIn("rms_math", {i["code"] for i in calc["issues"] if i["level"] == "review"})
        self.assertNotIn("expressions", plain["source"])
        decimal = self.run_map(start + b"2.8 }")
        self.assertEqual(decimal["scenario"], plain["scenario"])
        self.assertIn("rms_math", {i["code"] for i in decimal["issues"]})
        self.assertEqual(plain["scenario"], calc["scenario"])
        self.assertNotEqual(key(plain), key(calc))
        self.assertEqual(key(calc), key(self.run_map(start + b"(1 + 2) }")))
        blocked = self.run_map(start + b"(1 / 0) }", ok=False)
        self.assertFalse(blocked["source"]["generated"])
        self.assertFalse(blocked["scenario"]["units"])
        self.assertFalse(blocked["source"]["parsed"])

    def grouped_builder(self, cells, home=(4, 4), trees=()):
        # Force a small set of possible member positions without choosing a random seed
        # that happens to put the first object next to a particular obstacle.
        builder = Builder(SimpleNamespace(base=0), 9, 2, 771, self.profile, Issues(), None)
        builder.homes = {1: home}
        builder.occupied = {(x, y) for y in range(9) for x in range(9)} - set(cells)
        builder.forest = set(trees)
        return builder

    @staticmethod
    def stone_group(**options):
        attrs = dict(set_place_for_every_player=True, set_gaia_object_only=True, number_of_objects=2,
                     group_placement_radius=2, find_closest=True)
        return SimpleNamespace(number=102, attributes={**attrs, **options}, repeat=[])

    def test_backtrack_only_when_the_first_group_would_block_the_others(self):
        from sim.maps.rms import _space_groups, _spacing_search
        points = [(1, 2), (7, 2), (4, 2)]
        self.assertEqual(_spacing_search(points, 6, 2), (((1, 2), (7, 2)), None))
        self.assertEqual(_spacing_search(points, 7, 2), ((), 1))
        self.assertEqual(_spacing_search(points, 7, 9), ((), None))
        charges = []
        self.assertTrue(_space_groups(points, 6, 2, charges.append))
        self.assertEqual(points, [(4, 2), (1, 2), (7, 2)])
        self.assertGreater(sum(charges), 0)
        order = points.copy()
        self.assertFalse(_space_groups(points, 6, 2, charges.append))
        self.assertEqual(points, order)
        self.assertFalse(_space_groups(points, 7, 2, charges.append))
        self.assertEqual(points, order)

    def test_failed_placement_distinguishes_geometry_from_greedy_failure(self):
        builder = self.grouped_builder([(1, 1), (1, 2), (2, 1), (2, 2)])
        with self.assertRaisesRegex(ValueError, "达不到组距"):
            builder.actors(self.stone_group(number_of_groups=2, temp_min_distance_group_placement=3))
        info = builder.failure
        self.assertEqual((info["scope"], info["seat"]), ("player", 1))
        self.assertEqual((info["initialCenters"], info["centerSpan"], info["minimumSpacing"]), (4, 1, 3))
        self.assertEqual(info["limit"], "spacing")
        # A group that cannot grow from any of its legal anchors does not
        # prove that its minimum separation is impossible.
        builder = self.grouped_builder([(2, 2), (7, 7)])
        with self.assertRaisesRegex(ValueError, "未证明无解"):
            builder.actors(self.stone_group(set_tight_grouping=True))
        self.assertEqual(builder.failure["limit"], "search")
        self.assertEqual(builder.failure["mostPlaced"], 1)
        self.assertFalse(builder.objects)
        script = b"create_object STONE { number_of_objects 1 min_distance_to_players 101 }"
        doc = self.run_map(script, ok=False)
        failed = doc["source"]["placementFailure"]
        self.assertEqual((failed["limit"], failed["scope"]), ("distance", "nearest"))
        self.assertLess(failed["mapDistanceUpper"], 101)
        self.assertEqual(doc["source"]["generated"], False)
        self.assertFalse(doc["scenario"]["nodes"])
        self.assertNotIn("placementFailure", self.run_map(b"create_object GOLD {}")["source"])

    def test_tight_group_forest_clearance_is_checked_at_the_anchor(self):
        cells = [(4, 4), (5, 4)]
        b = self.grouped_builder(cells, trees=[(6, 4)])
        b.actors(self.stone_group(set_tight_grouping=True, avoid_forest_zone=1))
        self.assertEqual([o["pos"] for o in b.objects], [[4.5, 4.5], [5.5, 4.5]])
        for flags in ({}, dict(set_loose_grouping=True)):
            other = self.grouped_builder(cells, trees=[(6, 4)])
            with self.assertRaisesRegex(ValueError, "102"):
                other.actors(self.stone_group(**flags, avoid_forest_zone=1))
            self.assertFalse(other.objects)

    def test_tight_edge_rule_does_not_waive_bounds_or_terrain(self):
        cells = [(1, 4), (0, 4)]
        group = self.stone_group(set_tight_grouping=True, min_distance_to_map_edge=1)
        b = self.grouped_builder(cells, home=(0, 4))
        b.actors(group)
        self.assertEqual([o["pos"] for o in b.objects], [[1.5, 4.5], [.5, 4.5]])
        for blocked in ("water", "occupied"):
            b = self.grouped_builder(cells, home=(0, 4))
            if blocked == "water":
                b.tiles[4][0] = 1
            else:
                b.occupied.add((0, 4))
            with self.assertRaisesRegex(ValueError, "102"):
                b.actors(group)
            self.assertFalse(b.objects)

    def test_tight_groups_cannot_jump_a_hole_and_loose_groups_can(self):
        cells = [(4, 4), (6, 4)]
        b = self.grouped_builder(cells)
        with self.assertRaisesRegex(ValueError, "102"):
            b.actors(self.stone_group(set_tight_grouping=True))
        self.assertFalse(b.objects)
        for flags in ({}, dict(set_loose_grouping=True)):
            other = self.grouped_builder(cells)
            other.actors(self.stone_group(**flags))
            self.assertEqual(len(other.objects), 2)

    def test_explicit_radius_supports_a_square_and_keeps_groups_atomic(self):
        for flags in ({}, dict(set_loose_grouping=True), dict(set_tight_grouping=True)):
            b = self.grouped_builder([(4, 4), (5, 5)])
            b.actors(self.stone_group(**flags, group_placement_radius=1))
            self.assertEqual(len(b.objects), 2)
            small = self.grouped_builder([(4, 4), (5, 5)])
            with self.assertRaisesRegex(ValueError, "102"):
                small.actors(self.stone_group(**flags, group_placement_radius=0))
            self.assertFalse(small.objects)

    def test_implicit_villagers_require_an_explicit_request(self):
        for request, count in ((None, 0), (b"", 3), (b"number_of_objects 1", 1)):
            body = b"" if request is None else (
                b"create_object VILLAGER { set_place_for_every_player find_closest "
                b"min_distance_to_players 4 max_distance_to_players 5 "+request+b" }")
            doc = self.run_map(body)
            self.assertEqual(tag_map(doc)[0], "arabia-map")
            for seat in ("1", "2"):
                positions = [u["pos"] for u in doc["scenario"]["units"]
                             if str(u["owner"]) == seat and u["kind"] == self.worker]
                self.assertEqual(len(positions), count)
                for x, y in positions:
                    self.assertEqual(dist((floor(x), floor(y)), doc["starts"][seat]), 4)
            self.assertEqual(any(i["code"] == "villager_default" for i in doc["issues"]), count == 3)

    def test_individuals_vs_groups_and_temporary_vs_persistent_distance(self):
        doc = self.run_map(b"""
          create_object RELIC { number_of_objects 5 temp_min_distance_group_placement 15 }
          create_object GOLD { number_of_objects 3 number_of_groups 2 set_tight_grouping
                               min_distance_group_placement 9 }
          create_object STONE { number_of_objects 7 }
        """)
        relics = doc["markers"]["relics"]
        self.assertEqual(len(relics), 5)
        self.assertTrue(all(dist(a, b) >= 15 for a, b in combinations(relics, 2)))
        gold = [n["pos"] for n in doc["scenario"]["nodes"] if n["kind"] == "gold"]
        stone = [n["pos"] for n in doc["scenario"]["nodes"] if n["kind"] == "stone"]
        self.assertEqual((len(gold), len(stone)), (6, 7))
        self.assertGreaterEqual(dist(gold[0], gold[3]), 9)
        for anchor in gold[::3]:
            self.assertTrue(all(dist(anchor, p) >= 9 for p in stone))
        tile = (b" { set_place_for_every_player set_gaia_object_only "
                b"min_distance_to_players 5 max_distance_to_players 5 ")
        self.run_map(b"create_object GOLD"+tile+b"temp_min_distance_group_placement 20 } "
                     b"create_object STONE"+tile+b"}")
        self.run_map(b"create_object GOLD"+tile+b"min_distance_group_placement 20 } "
                     b"create_object STONE"+tile+b"}", ok=False)

    def test_known_visual_directives_are_metadata_not_mods(self):
        for code in (b"CC_WINTER", b"CC_DESERT", b"CC_JUNGLE", b"CC_AUTUMN"):
            middle = b"enable_waves 0\n<TERRAIN_GENERATION> color_correction "+code
            doc = self.run_map(b"", middle)
            self.assertEqual(doc["source"]["colorCorrection"], code.decode())
            self.assertIs(doc["source"]["waves"], False)
            self.assertEqual(doc["scenario"], self.run_map(b"")["scenario"])
            self.assertTrue({"rms_color", "rms_waves"} <= {i["code"] for i in doc["issues"]})
        for code in (b"enable_waves 2", b"enable_waves 1 enable_waves 0", b"color_correction CC_DESERT",
                     b"<TERRAIN_GENERATION> color_correction UNKNOWN",
                     b"<TERRAIN_GENERATION> color_correction CC_AUTUMN color_correction CC_WINTER",
                     b"<TERRAIN_GENERATION> enable_waves 0"):
            self.assertFalse(self.run_map(b"", code, ok=False)["source"]["parsed"])
        for symbol, number in [(b"DIRT_SNOW", b"33"), (b"GRASS_SNOW", b"34")]:
            self.assertEqual(self.run_map(b"", b"base_terrain "+symbol)["scenario"],
                             self.run_map(b"", b"base_terrain "+number)["scenario"])
            # Omitted land amount now targets the full map. Isolate aliases
            # with a bounded initial stamp so the snowy base remains visible.
            code = LAND.replace(b"base_size 6", b"base_size 6 number_of_tiles 0")
            doc = generate("snow.rms", code + b"base_terrain " + symbol + OBJECTS, self.profile, size=100)
            self.assertEqual(sum(row.count(int(number)) for row in doc["terrainIds"]), 9662)

    def test_omitted_gaia_owner_does_not_create_extra_neutral_resources(self):
        params = b" { set_place_for_every_player min_distance_to_players 6 max_distance_to_players 14 }\n"
        for kind, number in ((b"GOLD", 66), (b"STONE", 102), (b"BOAR", 48), (b"FORAGE", 59),
                             (b"DEER", 65), (b"OAKTREE", 349), (b"RELIC", 285)):
            with self.subTest(kind=kind):
                text = b"create_object "+kind+params
                no = self.run_map(text)
                self.assertIn(f"player_resource_{number}", {i["code"] for i in no["issues"]})
                self.assertFalse(no["scenario"]["nodes"] or no["markers"]["relics"])
                yes = self.run_map(text.replace(b"{ ", b"{ set_gaia_object_only "))
                self.assertEqual(len(yes["scenario"]["nodes"] or yes["markers"]["relics"]), 2)
                free = self.run_map(text.replace(b"set_place_for_every_player", b""))
                self.assertEqual(len(free["scenario"]["nodes"] or free["markers"]["relics"]), 1)
        livestock = {"livestock": {"speed": .7, "capture_radius": 7}}
        with patch.dict(self.profile.options["systems"], livestock):
            sheep = self.run_map(b"create_object SHEEP"+params)
        self.assertEqual(sorted(sheep["markers"]["herdOwners"].values()), [1, 2])

    def before_centres(self, data, ok=True):
        return self.run_map(b"", b"<OBJECTS_GENERATION>\n"+data, ok=ok)

    def test_same_number_obeys_first_radius_per_context_and_global_lookup_keeps_last_land(self):
        from sim.maps.rms_areas import ActorAreas
        zones = ActorAreas(60, lambda n: None)
        positive = SimpleNamespace(attributes={"actor_area_to_place_in": 4}, repeat=[])
        zones.paint(4, 3, 8, 8)
        zones.paint(4, 1, 24, 24)
        first = zones.selection(positive, None, 1)
        self.assertTrue(first(21, 27, False))
        self.assertFalse(first(20, 21, False))
        self.assertTrue(zones.selection(positive, 1, 1)(21, 27, False))
        with self.assertRaisesRegex(ValueError, "投放区 4"):
            zones.selection(positive, None, 1)
        zones.paint(4, 0, 15, 15, 1)
        after = zones.selection(positive, None, 1)
        self.assertTrue(after(15, 15, False))
        self.assertFalse(after(16, 15, False))
        self.assertFalse(after(8, 8, False))
        self.assertTrue(zones.selection(positive, 2, 1)(8, 8, False))
        self.assertTrue(zones.selection(positive, 0, 1)(8, 8, False))
        self.assertTrue(zones.selection(positive, None, 1)(8, 8, False))
        after_tc = self.run_map(b"create_actor_area 30 25 8 1 create_object GOLD { actor_area_to_place_in 8 }")
        self.assertIn("rms_empty_area", {i["code"] for i in after_tc["issues"]})
        self.assertFalse(any(n["kind"] == "gold" for n in after_tc["scenario"]["nodes"]))
        for obj in (b"STONE {", b"GOLD { override_actor_radius_if_required", b"GOLD { actor_area 9"):
            doc = self.run_map(b"create_actor_area 30 25 8 1 create_object "+obj+b" actor_area_to_place_in 8 }",
                               ok=False)
            self.assertIn("投放区 8", next(i["message"] for i in doc["issues"] if i["level"] == "block"))

    def test_declared_areas_use_tile_coordinates_and_precede_objects(self):
        # Declarations intentionally follow the only consumers. Each is a single tile.
        data = b"""
          create_object GOLD { number_of_objects 2 actor_area_to_place_in 20 }
          create_actor_area 43 45 20 0
          create_actor_area 50 55 20 0
        """
        doc = self.before_centres(data)
        self.assertEqual(doc["source"]["actorAreas"], {"static": 2, "attributes": 1})
        self.assertEqual(key(self.before_centres(data)), key(doc))
        gold = [n["pos"] for n in doc["scenario"]["nodes"] if n["kind"] == "gold"]
        self.assertEqual(sorted(map(tuple, gold)), [(43.5, 45.5), (50.5, 55.5)])
        self.assertIn("rms_actor_areas", {i["code"] for i in doc["issues"]})
        bad = self.before_centres(data.replace(b"objects 2", b"objects 3"), ok=False)
        self.assertTrue(bad["source"]["parsed"])
        self.assertFalse(bad["source"]["generated"])
        self.assertEqual(bad["source"]["placementFailure"]["group"], 3)

    def test_offboard_centres_clip_before_painting_and_multiple_avoidances_accumulate(self):
        data = b"""
          create_actor_area -1 5 200 1
          create_actor_area 0 5 201 0
          create_actor_area 0 6 202 0
          create_actor_area 2147483647 2147483647 203 1
          create_object STONE { actor_area_to_place_in 200
              avoid_actor_area 201 avoid_actor_area 202 avoid_actor_area 203 }
        """
        d = self.before_centres(data)
        self.assertEqual([tuple(n["pos"]) for n in d["scenario"]["nodes"] if n["kind"] == "stone"],
                         [(.5, 4.5)])
        self.assertEqual(d["source"]["actorAreas"]["attributes"], 4)
        self.before_centres(data.replace(b"avoid_actor_area 203", b"avoid_all_actor_areas"), ok=False)

    def test_visible_objects_create_square_clearance_in_order(self):
        data = b"""
          create_actor_area 44 48 1 0
          create_object GOLD { actor_area_to_place_in 1 actor_area 2 }
          create_object STONE { actor_area_to_place_in 2 number_of_objects 8 }
        """
        d = self.before_centres(data)
        expected = {(x, y) for x in range(43, 46) for y in range(47, 50)}-{(44, 48)}
        stone = {tuple(map(floor, n["pos"])) for n in d["scenario"]["nodes"] if n["kind"] == "stone"}
        self.assertEqual(stone, expected)
        other = self.run_map(b"create_object GOLD { number_of_objects 15 "
                             b"actor_area 3 actor_area_radius 5 avoid_actor_area 3 }")
        pos = [n["pos"] for n in other["scenario"]["nodes"] if n["kind"] == "gold"]
        self.assertEqual(len(pos), 15)
        self.assertTrue(all(max(abs(i-x), abs(j-y)) > 5 for (x, y), (i, j) in combinations(pos, 2)))

    def test_actor_areas_follow_the_placement_origin_and_never_move_other_seats(self):
        b = self.grouped_builder([(2, 2), (6, 6), (2, 3), (6, 7)])
        b.homes = {1: (2, 2), 2: (6, 6)}
        b.actors(self.stone_group(number_of_objects=1, actor_area=7))
        # Reverse the origins after creating the areas. Filtering the union would
        # assign both jobs to the wrong player with find_closest.
        b.homes = {2: (2, 2), 1: (6, 6)}
        b.actors(self.stone_group(number_of_objects=1, actor_area_to_place_in=7))
        self.assertEqual([o["pos"] for o in b.objects], [[2.5, 2.5], [6.5, 6.5], [6.5, 7.5], [2.5, 3.5]])

    def test_tight_group_avoidance_checks_only_the_centre_and_failed_groups_do_not_publish(self):
        for tight in (True, False):
            with self.subTest(tight=tight):
                b = self.grouped_builder([(4, 4), (5, 4)])
                b.areas.paint(2, 0, 5, 4)
                block = self.stone_group(actor_area=8, set_tight_grouping=tight, avoid_all_actor_areas=True)
                if tight:
                    b.actors(block)
                    self.assertEqual(len(b.objects), 2)
                    self.assertIn(8, b.areas.zones)
                else:
                    with self.assertRaisesRegex(ValueError, "102"):
                        b.actors(block)
                    self.assertFalse(b.objects)
                    self.assertNotIn(8, b.areas.zones)

    def test_invalid_area_parameters_conflicts_and_missing_producers_do_not_fall_back(self):
        for operation in (b"create_actor_area 10 10 0 0", b"create_actor_area 10 10 1 481",
                          b"create_actor_area 10 10 1", b"create_object GOLD { actor_area_radius 2 }",
                          b"create_object GOLD { actor_area 0 }", b"create_object GOLD { avoid_actor_area 99 }",
                          b"create_object GOLD { actor_area_to_place_in 99 }",
                          b"create_object GOLD { actor_area_to_place_in 2 avoid_actor_area 2 }",
                          b"create_object GOLD { actor_area 1 actor_area_radius -1 }",
                          b"create_object GOLD { actor_area 1 actor_area 2 }",
                          b"create_object GOLD { number_of_objects 0 actor_area 1 } "
                          b"create_object STONE { actor_area_to_place_in 1 }"):
            with self.subTest(operation=operation):
                self.assertFalse(self.run_map(operation, ok=False)["source"]["generated"])

    def test_de_terrain_clearance_consumes_one_optional_number(self):
        from sim.maps.rms_parser import Reader

        def terrain(suffix):
            data = (b"#const GAP 7\n<TERRAIN_GENERATION>\n"
                    b"create_terrain DIRT { number_of_tiles 0 number_of_clumps 4096 "
                    b"set_avoid_player_start_areas "+suffix+b" clumping_factor 20 }")
            issues = Issues()
            program = Reader("clear.rms", data, {}, 771, 2, 64, issues).parse()
            self.assertFalse([i for i in issues.output() if i["level"] == "block"])
            builder = Builder(program, 64, 2, 771, self.profile, issues, [None, None])
            builder.land_pass(program.blocks, {})
            builder.homes = {1: (16, 16), 2: (47, 47)}
            block, = program.blocks
            self.assertEqual(block.attributes["clumping_factor"], 20)
            stats = builder.patches(block)
            self.assertEqual(stats["placed"], stats["seeds"])
            self.assertEqual(stats["target"], 0)
            self.assertEqual(stats["clumps"], 999)
            return {(x, y) for y, row in enumerate(builder.tiles) for x, t in enumerate(row) if t == 6}

        # Avoidance is strict on seeds. Growth uses a probability, so a
        # solid exclusion disk for the entire patch is not an invariant.
        homes = [(16, 16), (47, 47)]
        outcomes = {}
        for suffix, radius in [(b"", 13), (b"13", 13), (b"12", 12), (b"0", 13), (b"1", 1),
                               (b"GAP", 7), (b"(GAP + 2)", 9), (b"rnd(3,3)", 3), (b"(1 / 1000000)", 13)]:
            with self.subTest(distance=suffix):
                painted = terrain(suffix)
                self.assertTrue(painted)
                closest = min(dist(p, home) for home in homes for p in painted)
                self.assertGreaterEqual(closest, radius)
                self.assertLess(closest, radius+3)
                if not suffix.startswith(b"rnd"):
                    self.assertEqual(painted, outcomes.setdefault(radius, painted))

    def test_terrain_clearance_rejects_bad_inputs_without_skipping_new_commands(self):
        for bad in (b"-1", b"481", b"1.5", b"new_opcode", b"1 2", b"3 set_avoid_player_start_areas"):
            with self.subTest(bad=bad):
                middle = b"<TERRAIN_GENERATION> create_terrain DIRT { set_avoid_player_start_areas "+bad+b" }"
                doc = self.run_map(b"", middle, ok=False)
                self.assertFalse(doc["source"]["parsed"] or doc["source"]["generated"])
                blocks = [i for i in doc["issues"] if i["level"] == "block"]
                self.assertTrue(blocks)
                if bad == b"new_opcode":
                    self.assertTrue(any("new_opcode" in row["message"] for row in blocks))

    def test_cliffs_hills_and_forests(self):
        middle = b"""
          <ELEVATION_GENERATION> enable_balanced_elevation
          create_elevation 2 { number_of_tiles 500 number_of_clumps 10 }
          <CLIFF_GENERATION> min_number_of_cliffs 3 max_number_of_cliffs 3
          min_length_of_cliff 4 max_length_of_cliff 4 min_distance_cliffs 1 cliff_curliness 35
          <TERRAIN_GENERATION>
          create_terrain FOREST { land_percent 4 number_of_clumps 7 set_avoid_player_start_areas }
        """
        objects = b"create_object GOLD { number_of_objects 15 avoid_forest_zone 3 }"
        doc = self.run_map(objects, middle)
        self.assertEqual(key(doc), key(self.run_map(objects, middle)))
        # Each step joins centres three tiles apart. The first walk
        # reaches a dead end after step three and must not teleport.
        self.assertEqual([len(row) for row in doc["cliffPaths"]], [10, 13, 13])
        self.assertEqual(doc["source"]["landscape"]["cliffTiles"], 36)
        world = create(doc, self.profile, seed=1, duration=90)
        for path in doc["cliffPaths"]:
            self.assertEqual(len(path) % 3, 1)
            self.assertTrue(all(x % 3 == y % 3 == 1 for x, y in path[::3]))
            self.assertTrue(all(dist(p, q) == 1 for p, q in zip(path, path[1:])))
            self.assertTrue(all(not world.grid.open(x, y, "land") for x, y in path))
        self.assertTrue(world.grid.forest)
        for n in doc["scenario"]["nodes"]:
            if n["kind"] == "gold":
                x, y = map(floor, n["pos"])
                self.assertTrue(all(max(abs(i-x), abs(j-y)) > 3 for i, j in world.grid.forest))

    def test_clump_scaling_does_not_scale_elevation_area(self):
        for op, quota, groups in ((b"set_scale_by_groups", 400, 5), (b"set_scale_by_size", 576, 4)):
            script = LAND+b"""
            <ELEVATION_GENERATION> create_elevation 2 { number_of_clumps 4 number_of_tiles 400
            """+op+b" }"+OBJECTS
            doc = generate("hills.rms", script, self.profile, size=120)
            self.assertTrue(doc["source"]["generated"])
            levels = doc["source"]["landscape"]["layers"]
            self.assertEqual([s["level"] for s in levels], [1, 2])
            self.assertEqual([s["target"] for s in levels], [quota, quota])
            self.assertEqual([s["clumps"] for s in levels], [groups, groups])
            self.assertEqual(levels[0]["raised"], quota)
            heights = doc["scenario"]["map"]["heights"]
            # Slope repair after growth may increase the final area.
            self.assertGreaterEqual(sum(z > 0 for row in heights for z in row), quota)
            self.assertTrue(any(2 in row for row in heights))

    def test_flat_terrain_flag_zero_spacing_and_no_smoothing_without_section(self):
        plate = b"""<LAND_GENERATION> base_terrain DESERT
            create_land { terrain_type GRASS base_elevation 5 base_size 2
            number_of_tiles 0 land_position 50 50 }
        """
        def generate_map(extra):
            doc = generate("ledge.rms", plate+extra, self.profile, size=60)
            self.assertTrue(doc["source"]["generated"])
            self.assertFalse(doc["trainingEligible"])
            return doc
        raw = generate_map(b"")["scenario"]["map"]["heights"]
        ramp = generate_map(b"<ELEVATION_GENERATION>")["scenario"]["map"]["heights"]
        self.assertTrue(any(abs(a-b) > 1 for row in raw for a, b in zip(row, row[1:])))
        self.assertFalse(any(abs(a-b) > 1 for row in ramp for a, b in zip(row, row[1:])))
        paint = b"""<ELEVATION_GENERATION>
            <TERRAIN_GENERATION> create_terrain DIRT { base_terrain DESERT number_of_tiles 3300 """
        bare = generate_map(paint+b"}")["terrainIds"]
        flat = generate_map(paint+b"set_flat_terrain_only }")["terrainIds"]
        self.assertEqual(flat, bare)
        spaced = generate_map(paint+b"set_flat_terrain_only spacing_to_other_terrain_types 1 }")
        self.assertNotEqual(spaced["terrainIds"], bare)

    def test_no_partial_or_ambiguous_results(self):
        for op in (b"find_closest", b"set_scaling_to_map_size set_scaling_to_map_size",
                   b"avoid_forest_zone -1", b"min_distance_group_placement 5 number_of_objects 9999",
                   b"number_of_groups 1 number_of_objects 3 group_placement_radius 0"):
            doc = self.run_map(b"create_object GOLD { "+op+b" }", ok=False)
            self.assertFalse(doc["source"]["generated"])
        self.run_map(b"", b"<CLIFF_GENERATION> min_number_of_cliffs 10 max_number_of_cliffs 1", ok=False)
        self.run_map(b"", b"<PLAYER_SETUP> ai_info_map_type COASTAL 1 0 0", ok=False)


@unittest.skipUnless(os.getenv("AOE2_MAP_SAMPLES") and os.getenv("AOE2_TEST_PROFILES"),
                     "requires a public script and converted profile")
class ExplicitTerrainDistance(unittest.TestCase):
    def test_distance_in_real_block_and_unsupported_features_remain_separate(self):
        path = Path(os.environ["AOE2_MAP_SAMPLES"]) / "Charybdis.rms"
        if not path.is_file():
            self.skipTest("community distance sample not selected")
        raw = path.read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),
                         "83b9fca8f309515cbaee64ec839509da5f8af36ac5addaaea4cca9efb1733870")
        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        doc = generate(path.name, raw, profile, players=2, seed=771, size=120)
        self.assertFalse(doc["source"]["parsed"] or doc["source"]["generated"] or doc["trainingEligible"])
        self.assertFalse(doc["scenario"]["nodes"])
        radius = [r for r in doc["issues"] if r["code"] == "rms_terrain_avoidance"]
        self.assertEqual(len(radius), 1)
        self.assertEqual(radius[0]["count"], 2)
        self.assertEqual([s.split(" · ")[-1] for s in radius[0]["examples"]], ["L5297", "L5332"])
        problems = [i for i in doc["issues"] if i["level"] == "block"]
        self.assertFalse(any(i["message"].endswith(" 12") for i in problems))
        self.assertTrue(any("force_placement" in i["message"] for i in problems))
        self.assertIn("object_304", {i["code"] for i in problems})
        self.assertEqual(doc["source"]["actorAreas"], {"static": 0, "attributes": 201})
        self.assertFalse(any("actor_area" in v["message"] for v in problems))


@unittest.skipUnless(os.getenv("AOE2_MAP_TRIG") and os.getenv("AOE2_TEST_PROFILES"),
                     "needs the public T-West July 2026 sample and live-v1")
class CommunityMath(unittest.TestCase):
    def test_script_math_is_reproducible_but_missing_effects_still_block(self):
        from math import cos, radians, sin
        from sim.maps.rms_parser import Reader

        path = Path(os.environ["AOE2_MAP_TRIG"])
        data = path.read_bytes()
        self.assertEqual(sha256(data).hexdigest(),
                         "5fa0e7a9e0e8e1d5c63afbd71c56af7037ff94d6718bf1c6b17b8bf68bdce747")
        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        for seed in (0, 1, 15, 771):
            with self.subTest(seed=seed):
                def read():
                    obj = Reader(path.name, data, {}, seed, 2, 120, Issues())
                    return obj.parse(), obj.constants

                program, numbers = read()
                self.assertEqual(read(), (program, numbers))
                self.assertEqual(program.expressions, 14)
                x, y, area, radius, where = program.actor_areas[1]
                self.assertEqual((x, y), (round(numbers["x"]), round(numbers["y"])))
                self.assertEqual((area, radius), (2, 0))
                self.assertTrue(where.endswith("L64"))
                angle = radians(numbers["degrees"])
                for label, function in (("cos", cos), ("sin", sin)):
                    self.assertAlmostEqual(numbers[label], function(angle), delta=.0017)
                self.assertAlmostEqual(numbers["x"], 59 + 20*numbers["cos"])
                self.assertAlmostEqual(numbers["y"], 59 + 20*numbers["sin"])
        doc = generate(path.name, data, profile, seed=771, players=2, size=120)
        self.assertEqual(doc["source"]["expressions"], 14)
        self.assertFalse(doc["source"]["generated"])
        self.assertFalse(doc["trainingEligible"])
        self.assertEqual(doc["source"]["deSeedParity"], "not_verified")
        errors = [v for v in doc["issues"] if v["level"] == "block"]
        self.assertNotIn("object_0", {v["code"] for v in errors})
        self.assertEqual(doc["source"]["actorAreas"], {"static": 2, "attributes": 2})
        self.assertFalse(any("actor_area" in v["message"] for v in errors))
        for name in ("effect_amount", "flag_a"):
            self.assertTrue(any(name in v["message"] and v["examples"] for v in errors), name)


@unittest.skipUnless(os.getenv("AOE2_MAP_RMS_CASES") and os.getenv("AOE2_TEST_PROFILES"),
                     "needs a local public RMS sample and the live-v1 conversion")
class Community(unittest.TestCase):
    def test_community_stone_groups_on_crowded_maps(self):
        # These are complete externally authored input files, never embedded in tests.
        path = Path(os.environ["AOE2_MAP_RMS_CASES"]) / "arabia_extra_gold.rms"
        raw = path.read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),
                         "5d95fae8f53ca8d0ccda5f1580f436b945581f98c96cb11a55b1acd718f100f9")
        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        for players, size, seed, total, extra in ((6, 120, 1, 62, 8), (6, 120, 771, 62, 8),
                                                  (8, 144, 771, 88, 16), (6, 144, 1, 70, 16),
                                                  (6, 144, 7, 70, 16), (4, 120, 771, 44, 8)):
            with self.subTest(players=players, size=size, seed=seed):
                doc = generate(path.name, raw, profile, players=players, size=size, seed=seed)
                self.assertTrue(doc["source"]["generated"], doc["issues"][-1:])
                self.assertFalse(doc["trainingEligible"])
                self.assertEqual(doc["source"]["deSeedParity"], "not_verified")
                world = create(doc, profile, seed=771, duration=300,
                               civs=("celts", "ethiopians") * (players//2))
                audit(world)
                stone = [tuple(map(floor, n.pos)) for n in world.nodes.values() if n.kind == "stone"]
                self.assertEqual(len(stone), total)
                self.assertEqual(len(set(stone)), total)
                self.assertTrue(world.grid.forest.isdisjoint(stone))
                anchors = stone[total-extra::4]
                self.assertTrue(all(max(abs(i-x), abs(j-y)) >= 24
                                    for (x, y), (i, j) in combinations(anchors, 2)))
                self.assertTrue(all(max(abs(i-x), abs(j-y)) >= 40
                                    for (x, y) in anchors for i, j in doc["starts"].values()))
                if (players, size) in ((6, 144), (4, 120)):
                    self.assertIn("rms_group_search", {item["code"] for item in doc["issues"]})
                for start in range(total-extra, total, 4):
                    group = stone[start:start+4]
                    x, y = group[0]
                    self.assertTrue(all(max(abs(i-x), abs(j-y)) > 3 for i, j in world.grid.forest))
                    for idx, (x, y) in enumerate(group[1:], 1):
                        self.assertTrue(any(max(abs(x-i), abs(y-j)) == 1 for i, j in group[:idx]))
        for seed, players, size, number, centres, upper, spacing_capacity, span in (
                (1, 4, 120, 102, 49, 42, None, 19), (1, 8, 120, 126, 0, 34, None, None),
                (7, 8, 120, 126, 0, 39, None, None), (1, 8, 144, 102, 46, 42, 2, 80),
                (7, 8, 144, 102, 266, 48, None, 21)):
            with self.subTest(seed=seed, players=players, size=size):
                doc = generate(path.name, raw, profile, players=players, size=size, seed=seed)
                self.assertTrue(doc["source"]["parsed"])
                self.assertFalse(doc["source"]["generated"])
                self.assertFalse(doc["scenario"]["nodes"])
                problem = next(i for i in doc["issues"] if i["code"] == "rms_generation")
                self.assertIn(str(number), problem["message"])
                self.assertIn("可试中心 0 个", problem["message"])
                self.assertTrue(problem["examples"])
                data = doc["source"]["placementFailure"]
                self.assertEqual(data["line"], problem["examples"][0])
                self.assertEqual(data["objectId"], number)
                self.assertEqual(data["minimumDistance"], 40)
                self.assertEqual(data["initialCenters"], centres)
                self.assertEqual(data["mapDistanceUpper"], upper)
                self.assertEqual(data["centerSpan"], span)
                if number == 126:
                    self.assertEqual(data["limit"], "distance")
                else:
                    self.assertEqual(data["limit"], "spacing")
                    self.assertEqual(data["minimumSpacing"], 24)
                    if spacing_capacity is None:
                        self.assertLess(data["centerSpan"], data["minimumSpacing"])
                    else:
                        self.assertEqual(data["maxCompatibleCenters"], spacing_capacity)
                        self.assertIn(f"最多同时选择 {spacing_capacity} 个", problem["message"])
                        self.assertEqual(data["groups"], 4)
                self.assertFalse(doc["trainingEligible"])

    def test_community_winter_aliases_do_not_change_object_ids(self):
        path = Path(os.environ["AOE2_MAP_RMS_CASES"]) / "wheel_of_fortune.rms"
        if not path.exists():
            self.skipTest("winter script not selected")
        raw = path.read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),
                         "3d4674e5dd3a1c4d9c37aca717663b9e9d209284a9bb110973c5ab260342bec4")
        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        doc = generate(path.name, raw, profile, players=2, size=120, seed=771)
        source = doc["source"]
        self.assertTrue(source["parsed"])
        self.assertEqual(source["colorCorrection"], "CC_WINTER")
        self.assertEqual(source["blocks"], 302)
        self.assertFalse(source["generated"] or doc["trainingEligible"] or doc["scenario"]["nodes"])
        errors = {r["code"]: r for r in doc["issues"] if r["level"] == "block"}
        self.assertEqual(set(errors), {"object_639", "object_1970", "object_1966", "object_1968"})
        for number, alias, name in ((1966, "ARCTIC_HARE", "刘备"), (1968, "ARCTIC_FOX", "火焰弓箭手"),
                                    (1970, "POLAR_BEAR", "精锐火焰弓箭手")):
            line = errors[f"object_{number}"]
            self.assertIn(alias, line["message"])
            self.assertIn(name, line["message"])
            self.assertTrue(line["examples"])
        self.assertIn("DLC_PENGUIN", errors["object_639"]["message"])

    def test_visible_teammates_are_not_enemies(self):
        from sim.maps.__main__ import parser
        from sim.maps.diagnostics import run
        path = Path(os.environ["AOE2_MAP_RMS_CASES"]) / "arabia_extra_gold.rms"
        root = Path(self.enterContext(TemporaryDirectory()))
        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        maps = Library(profile, root)
        card = maps.add(path.name, path.read_bytes(), seed=771, players=4, size=168, teams="1,1,2,2")
        self.assertFalse(card["blocked"], card["issues"])
        args = parser().parse_args(["--data-dir", str(root), "--builtin-only", "play", card["id"],
                                    "--civs", "britons,vikings,byzantines,celts", "--ticks", "1",
                                    "--ack-diagnostic"])
        result = run(maps, {}, args)
        self.assertEqual(len(result["players"]), 4)
        for row in result["players"].values():
            self.assertEqual(row["initialView"]["enemies"], 0)
            self.assertEqual(row["initialView"]["allied"], 5)

    def test_community_script_with_hills_cliffs_villagers(self):
        path = Path(os.environ["AOE2_MAP_RMS_CASES"]) / "arabia_extra_gold.rms"
        raw = path.read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),
                         "5d95fae8f53ca8d0ccda5f1580f436b945581f98c96cb11a55b1acd718f100f9")
        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        maps = Library(profile, self.enterContext(TemporaryDirectory()))
        card = maps.add(path.name, raw, seed=771, players=2, size=120)
        self.assertFalse(card["blocked"], card["issues"])
        self.assertTrue(card["source"]["generated"])
        self.assertTrue(card["source"]["parsed"])
        self.assertFalse(card["trainingEligible"])
        self.assertEqual(card["source"]["deSeedParity"], "not_verified")
        self.assertEqual(card["id"], maps.add(path.name, raw, seed=771, players=2, size=120)["id"])
        doc = maps.get(card["id"])
        self.assertEqual(tag_map(doc), ("arabia-map", "tiny-map"))
        self.assertGreaterEqual(len(doc["cliffPaths"]), 3)
        world = create(doc, profile, seed=771, duration=300, civs=("celts", "ethiopians"))
        audit(world)
        self.assertEqual(Counter(u.kind for u in world.units.values()), dict(town_center=2, villager=6, scout=2))
        self.assertGreater(len(world.grid.forest), 1000)
        blocked = {tuple(p) for line in doc["cliffPaths"] for p in line}
        self.assertFalse(blocked & world.grid.forest)
        self.assertTrue(all(not world.grid.open(x, y, "land") for x, y in blocked))
        for node in world.nodes.values():
            self.assertNotIn(tuple(map(floor, node.pos)), blocked)
        self.assertEqual(len(doc["markers"]["relics"]), 5)
        self.assertEqual(len(world.nodes), card["counts"]["nodes"])
