from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from math import floor, hypot
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from sim import Order, Rules, World, armies
from sim.armies import load, main, play, series, setup
from sim.run import run

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def _assert_no_overlap(test_case, world):
    mobile = []
    building_tiles = set()
    for u in world.units.values():
        spec = world.spec(u)
        test_case.assertTrue(world.grid.contains(u.pos))
        if spec.footprint:
            tiles = set(world.grid.footprint(u.pos, spec.footprint))
            test_case.assertFalse(building_tiles & tiles)
            building_tiles |= tiles
        else:
            test_case.assertTrue(world.grid.allows(u.pos, spec.medium))
            mobile.append((u.id, u.x, u.y, spec.radius))
    for uid, x, y, _ in mobile:
        test_case.assertNotIn((floor(x), floor(y)), building_tiles, f"unit {uid} overlaps building")
    for i, (id_a, ax, ay, ra) in enumerate(mobile):
        for id_b, bx, by, rb in mobile[i + 1 :]:
            test_case.assertGreaterEqual(
                hypot(ax - bx, ay - by),
                ra + rb - 1e-9,
                f"units {id_a} and {id_b} overlap at spawn",
            )


class ArmiesTests(unittest.TestCase):
    def test_2v1_non_contiguous_ids_teams_and_no_friendly_fire(self):
        cfg = load(EXAMPLES / "armies_2v1.json")
        original = deepcopy(cfg)
        result = play(cfg, seed=7, trace=True)
        # Input dict must never be mutated.
        self.assertEqual(cfg, original)
        self.assertEqual(result["status"], "win")
        self.assertEqual(result["winners"], [9])
        self.assertEqual(set(result["players"]), {"2", "5", "9"})
        self.assertEqual(result["players"]["2"]["age"], 3)
        self.assertEqual(result["players"]["9"]["age"], 4)
        self.assertEqual(result["players"]["9"]["techs"], ("forging", "scale"))
        self.assertEqual(result["teams"]["1"]["seats"], [2, 5])
        self.assertFalse(result["teams"]["1"]["winner"])
        self.assertEqual(result["teams"]["2"]["seats"], [9])
        self.assertTrue(result["teams"]["2"]["winner"])
        self.assertGreater(result["events"]["damage"], 0)
        self.assertEqual(result["commands"]["rejected"], 0)
        self.assertGreater(result["commands"]["accepted"], 0)

        # Verify zero friendly fire across every fire, damage, and attack event.
        w, _ = setup(cfg, seed=7)
        _assert_no_overlap(self, w)
        owners = {}
        for ev in result["trace"]:
            if ev["event"] == "spawn":
                owners[ev["actor"]] = ev["owner"]
            elif ev["event"] in ("fire", "damage"):
                src = owners[ev["actor"]]
                dst = owners[ev["target"]]
                self.assertFalse(w.allied(src, dst), f"friendly fire event: {ev}")
            elif ev["event"] == "accepted" and ev["verb"] == "attack":
                src = ev["owner"]
                dst = owners[ev["target"]]
                self.assertFalse(w.allied(src, dst), f"attack on ally: {ev}")

        # Verify reproducibility on identical seed and config.
        again = play(cfg, seed=7, trace=True)
        self.assertEqual(result, again)

    def test_ally_team_win_and_controller_never_targets_visible_ally(self):
        cfg = {
            "schema": "sim.armies.v1",
            "map": {"terrain": "open", "width": 36, "height": 28},
            "limit_s": 120,
            "seats": [
                {"id": 11, "team": 4, "tactic": "focus", "pos": [8.5, 11.5], "roster": "knight:4"},
                {"id": 22, "team": 4, "tactic": "kite", "pos": [8.5, 16.5], "roster": "crossbowman:5"},
                {"id": 33, "team": 9, "tactic": "charge", "pos": [26.5, 14.0], "roster": "militia:5"},
            ],
        }
        w, bots = setup(cfg, seed=3)
        _assert_no_overlap(self, w)
        # Seats 11 and 22 can see each other at tick 0 but cannot see seat 33 yet.
        view11 = w.observe(11)
        self.assertTrue(view11.visible)
        self.assertTrue(all(c.owner in view11.allies for c in view11.visible))
        orders11 = tuple(bots[11](view11))
        self.assertTrue(all(o.verb != "attack" for o in orders11))

        res = play(cfg, seed=3, trace=True)
        self.assertEqual(res["status"], "win")
        self.assertEqual(res["winners"], [11, 22])
        self.assertTrue(res["teams"]["4"]["winner"])
        self.assertFalse(res["teams"]["9"]["winner"])
        self.assertEqual(res["commands"]["rejected"], 0)

    def test_ffa3_mixed_shore_heterogeneous_rosters_and_rotations(self):
        cfg = load(EXAMPLES / "armies_ffa3.json")
        w0, _ = setup(cfg, seed=11, rotation=0)
        w1, _ = setup(cfg, seed=11, rotation=1)
        w2, _ = setup(cfg, seed=11, rotation=2)
        w3, _ = setup(cfg, seed=11, rotation=3)
        for world in (w0, w1, w2):
            _assert_no_overlap(self, world)
        self.assertEqual(w0.checksum(), w3.checksum())

        # Check seats actually moved to rotated positions across rotation 0, 1, 2.
        def seat_mean_x(world, sid):
            xs = [u.x for u in world.units.values() if u.owner == sid]
            return sum(xs) / len(xs)

        xs0 = [seat_mean_x(w0, sid) for sid in (3, 7, 14)]
        xs1 = [seat_mean_x(w1, sid) for sid in (3, 7, 14)]
        self.assertNotAlmostEqual(xs0[0], xs1[0], places=1)
        self.assertAlmostEqual(xs1[0], xs0[1], delta=1.5)

        sweep = series(cfg, seed=11, repeats=1, rotations=True, reverse_pairs=True)
        self.assertEqual(sweep["games"], 6)
        self.assertEqual(sweep["rotations"], [0, 1, 2])
        self.assertEqual(sweep["direction_disagreements"], 0)
        for row in sweep["rows"]:
            self.assertIn(row["status"], ("win", "timeout"))
            self.assertEqual(row["commands"]["rejected"], 0)
            self.assertEqual(set(row["teams"]), {"solo:3", "solo:7", "solo:14"})
        # At least one decisive settlement occurred in the FFA sweep.
        self.assertTrue(any(row["status"] == "win" for row in sweep["rows"]))

    def test_pure_water_sized_map_and_asymmetric_unit_counts(self):
        cfg = {
            "schema": "sim.armies.v1",
            "map": {"terrain": "water", "width": 44, "height": 28},
            "limit_s": 120,
            "jitter": 0.12,
            "seats": [
                {"id": 6, "team": 1, "tactic": "kite", "techs": ["fletching"], "roster": "galley:7"},
                {"id": 19, "team": 2, "tactic": "charge", "roster": "fire_ship:2"},
                {"id": 25, "team": 3, "tactic": "focus", "roster": "galley:1,fire_ship:3"},
            ],
        }
        w, _ = setup(cfg, seed=17)
        self.assertEqual((w.grid.width, w.grid.height), (44, 28))
        self.assertTrue(all(set(row) == {"~"} for row in w.grid.rows))
        _assert_no_overlap(self, w)
        a = play(cfg, seed=17)
        b = play(cfg, seed=17, reverse=True)
        self.assertEqual(a["status"], "win")
        self.assertEqual(a["status"], b["status"])
        self.assertEqual(a["winners"], b["winners"])
        self.assertEqual(a["teams"], b["teams"])
        self.assertEqual(a["events"], b["events"])

    def test_custom_fortified_terrain_damaged_armies_and_exact_mirror(self):
        cfg = load(EXAMPLES / "armies_fortress.json")
        w0, _ = setup(cfg, seed=5, reverse=False)
        w1, _ = setup(cfg, seed=5, reverse=True)
        _assert_no_overlap(self, w0)
        _assert_no_overlap(self, w1)
        self.assertEqual(w0.grid.rows, tuple(r[::-1] for r in w1.grid.rows))

        # Check damaged HP and garrison carried into World, and exact mirrored coordinates.
        for uid, u0 in w0.units.items():
            u1 = w1.units[uid]
            self.assertEqual((u0.owner, u0.kind, u0.hp, u0.capacity_used),
                             (u1.owner, u1.kind, u1.hp, u1.capacity_used))
            self.assertAlmostEqual(u0.x + u1.x, w0.grid.width)
            self.assertAlmostEqual(u0.y, u1.y)
        towers = [u for u in w0.units.values() if u.kind == "tower"]
        self.assertEqual(len(towers), 1)
        self.assertEqual(towers[0].hp, 520)
        self.assertEqual(towers[0].capacity_used, 3)

        a = play(cfg, seed=5, reverse=False, trace=True)
        b = play(cfg, seed=5, reverse=True, trace=True)
        self.assertEqual(a["status"], "win")
        self.assertEqual(a["winners"], [4])
        self.assertEqual(a["teams"], b["teams"])
        self.assertEqual(a["events"], b["events"])
        self.assertEqual(a["time"], b["time"])
        self.assertEqual(a["commands"]["by_seat"], b["commands"]["by_seat"])
        # Verify trace geometry is mirrored tick-for-tick.
        width = w0.grid.width
        self.assertEqual(len(a["trace"]), len(b["trace"]))
        for left, right in zip(a["trace"], b["trace"]):
            lcopy, rcopy = dict(left), dict(right)
            for key in ("pos", "point", "destination", "aim"):
                p, q = lcopy.pop(key, None), rcopy.pop(key, None)
                if p is not None or q is not None:
                    self.assertAlmostEqual(p[0] + q[0], width)
                    self.assertAlmostEqual(p[1], q[1])
            self.assertEqual(lcopy, rcopy)

    def test_auto_layout_reserves_upgraded_radius_and_mirrors(self):
        raw = Rules.load().export()
        raw["types"]["battering_ram"] = dict(raw["types"]["ram"], radius=0.9)
        raw["techs"]["up"] = dict(producer="workshop", age=3, seconds=1, cost=[1, 0, 0, 0],
                                  convert=["ram", "battering_ram"])
        rules = Rules.from_dict(raw)

        def build(techs, *, reverse=False, side=None, **options):
            seats = [dict(id=1, age=3, techs=techs, **(side or {"roster": {"ram": 4}})),
                     dict(id=2, age=3, roster={"ram": 1})]
            return setup(dict(seats=seats, **options), rules=rules, reverse=reverse)[0]

        def closest(w):
            own = [u for u in w.units.values() if u.owner == 1]
            return min(hypot(a.x - b.x, a.y - b.y) for i, a in enumerate(own) for b in own[:i])

        for options in ({}, {"jitter": 0.3}, {"map": {"terrain": "custom", "rows": ["." * 24] * 18}}):
            for units in ({"roster": {"ram": 4}}, {"units": [{"kind": "ram", "count": 4}]},
                          {"roster": {"ram": 3}, "units": [{"kind": "ram", "offset": [0, 0]}]}):
                with self.subTest(options=options, units=units):
                    left = build(["up"], side=units, **options)
                    right = build(["up"], side=units, reverse=True, **options)
                    for w in (left, right):
                        self.assertEqual({u.kind for u in w.units.values() if u.owner == 1}, {"battering_ram"})
                        _assert_no_overlap(self, w)
                        self.assertGreaterEqual(closest(w), 1.8 - 1e-9)
                    self.assertEqual([(left.grid.width - u.x, u.y) for u in left.units.values()],
                                     [u.pos for u in right.units.values()])
        # The small rank keeps its previous 1.1-tile layout.
        plain = build([])
        self.assertAlmostEqual(closest(plain), 1.1)
        _assert_no_overlap(self, plain)
        # Explicit coordinates are never moved to make room: they are still refused.
        fixed = {"units": [{"kind": "ram", "pos": [6.5, 6.5]}, {"kind": "ram", "pos": [7.6, 6.5]}]}
        build([], side=fixed)
        with self.assertRaisesRegex(ValueError, "overlapping unit position"):
            build(["up"], side=fixed)
        # A map without room for the upgraded size is refused instead of overlapping.
        tight = {"map": {"terrain": "custom", "rows": ["." * 8] * 2}}
        with self.assertRaisesRegex(ValueError, "without overlap"):
            build(["up"], side={"roster": {"ram": 9}}, **tight)

    def test_layout_specs_match_the_spawned_world(self):
        raw = Rules.load().export()
        raw["types"]["battering_ram"] = dict(raw["types"]["ram"], radius=0.9)
        raw["techs"]["age_ram"] = dict(producer="town_center", age=2, seconds=1, cost=[1, 0, 0, 0], new_age=3,
                                       convert=["ram", "battering_ram"])
        raw["civilizations"] = {"swap": {"replacements": {"knight": "scout"}}}
        rules = Rules.from_dict(raw)
        for age, civ, techs in ((2, "", []), (3, "", ["forging"]), (3, "swap", []), (4, "swap", ["scale"])):
            with self.subTest(age=age, civ=civ, techs=techs):
                seat = dict(id=1, age=age, civ=civ, techs=techs, roster={"ram": 2, "knight": 2})
                w, _ = setup(dict(seats=[seat, dict(id=2, roster={"scout": 1})]), rules=rules)
                spec_of, player = armies._starting_specs(seat, rules), w.players[1]
                for kind in rules.types:
                    self.assertEqual(spec_of(kind), player.types[player.aliases.get(kind, kind)])
                _assert_no_overlap(self, w)

    def test_timeout_behavior(self):
        cfg = {
            "schema": "sim.armies.v1",
            "map": {"terrain": "open", "width": 40, "height": 20},
            "limit_s": 5,
            "seats": [
                {"id": 1, "team": 1, "tactic": "guard", "roster": "archer:2"},
                {"id": 2, "team": 2, "tactic": "guard", "roster": "archer:2"},
            ],
        }
        res = play(cfg, seed=1)
        self.assertEqual(res["status"], "timeout")
        self.assertEqual(res["winners"], [])
        self.assertEqual(res["time"], 5.0)
        self.assertEqual(res["teams"]["1"]["winner"], False)
        self.assertEqual(res["teams"]["2"]["winner"], False)

    def test_no_global_peeking_hidden_enemies_cannot_change_orders(self):
        base = {
            "schema": "sim.armies.v1",
            "map": {"terrain": "open", "width": 48, "height": 32},
            "limit_s": 60,
            "seats": [
                {"id": 2, "team": 1, "tactic": "focus", "pos": [6.5, 16.0], "roster": "knight:3,archer:2"},
                {"id": 8, "team": 2, "tactic": "charge", "pos": [40.5, 16.0], "roster": "militia:2"},
            ],
        }
        alt = deepcopy(base)
        alt["seats"][1]["roster"] = "knight:6,crossbowman:5"

        w_base, bots_base = setup(base, seed=42)
        w_alt, bots_alt = setup(alt, seed=42)
        self.assertFalse(hasattr(bots_base[2], "world"))
        self.assertEqual(w_base.observe(2), w_alt.observe(2))
        self.assertEqual(tuple(bots_base[2](w_base.observe(2))), tuple(bots_alt[2](w_alt.observe(2))))

        # Adding an unseen enemy reinforcement in a forked world also cannot change seat 2's orders.
        forked = w_base.fork()
        forked.spawn(8, "castle", (40, 26))
        self.assertEqual(w_base.observe(2), forked.observe(2))
        self.assertEqual(tuple(bots_base[2](w_base.observe(2))), tuple(bots_base[2](forked.observe(2))))

    def test_external_controller_compatibility(self):
        cfg = {
            "schema": "sim.armies.v1",
            "map": {"terrain": "open", "width": 32, "height": 20},
            "limit_s": 40,
            "seats": [
                {"id": 3, "team": 1, "tactic": "charge", "roster": "knight:3"},
                {"id": 9, "team": 2, "tactic": "guard", "roster": "militia:2"},
            ],
        }

        def passive_bot(view):
            for u in view.own:
                if u.order.verb != "guard":
                    yield Order(u.id, "guard")

        # Pattern 1: setup() + manual replacement + shared sim.run.run()
        w, bots = setup(cfg, seed=4)
        self.assertIsInstance(w, World)
        bots[3] = passive_bot
        res_run = run(w, bots, interval=1)
        self.assertEqual(res_run["status"], "timeout")

        # Pattern 2: play() with controllers override
        res_play = play(cfg, seed=4, controllers={3: passive_bot})
        self.assertEqual(res_play["status"], "timeout")
        self.assertEqual(res_play["players"]["3"]["tactic"], "external")
        self.assertEqual(res_play["players"]["9"]["tactic"], "guard")
        with self.assertRaises(ValueError):
            play(cfg, controllers={99: passive_bot})

    def test_reject_illegal_layouts_and_malformed_configs(self):
        valid_base = {
            "schema": "sim.armies.v1",
            "map": {"terrain": "open", "width": 32, "height": 20},
            "seats": [
                {"id": 1, "team": 1, "roster": "knight:2"},
                {"id": 2, "team": 2, "roster": "pikeman:2"},
            ],
        }
        bad_configs = [
            # Wrong schema / unknown key
            dict(valid_base, schema="sim.armies.v99"),
            dict(valid_base, mystery=1),
            # Fewer than 2 seats or only one side
            dict(valid_base, seats=[{"id": 1, "team": 1, "roster": "knight:2"}]),
            dict(valid_base, seats=[
                {"id": 1, "team": 5, "roster": "knight:2"},
                {"id": 2, "team": 5, "roster": "pikeman:2"},
            ]),
            # Duplicate / invalid IDs
            dict(valid_base, seats=[
                {"id": 2, "team": 1, "roster": "knight:2"},
                {"id": 2, "team": 2, "roster": "pikeman:2"},
            ]),
            dict(valid_base, seats=[
                {"id": True, "team": 1, "roster": "knight:2"},
                {"id": 2, "team": 2, "roster": "pikeman:2"},
            ]),
            # Unknown unit / structure in roster / empty seat
            dict(valid_base, seats=[
                {"id": 1, "team": 1, "roster": "dragon:2"},
                {"id": 2, "team": 2, "roster": "pikeman:2"},
            ]),
            dict(valid_base, seats=[
                {"id": 1, "team": 1, "roster": "castle:1"},
                {"id": 2, "team": 2, "roster": "pikeman:2"},
            ]),
            dict(valid_base, seats=[
                {"id": 1, "team": 1},
                {"id": 2, "team": 2, "roster": "pikeman:2"},
            ]),
            # Invalid tech / age-up tech
            dict(valid_base, seats=[
                {"id": 1, "team": 1, "techs": ["feudal"], "roster": "knight:2"},
                {"id": 2, "team": 2, "roster": "pikeman:2"},
            ]),
            dict(valid_base, seats=[
                {"id": 1, "team": 1, "techs": ["fletching", "fletching"], "roster": "archer:2"},
                {"id": 2, "team": 2, "roster": "pikeman:2"},
            ]),
            # Terrain/medium mismatch
            dict(valid_base, map={"terrain": "open"}, seats=[
                {"id": 1, "team": 1, "roster": "galley:2"},
                {"id": 2, "team": 2, "roster": "knight:2"},
            ]),
            dict(valid_base, map={"terrain": "water"}, seats=[
                {"id": 1, "team": 1, "roster": "knight:2"},
                {"id": 2, "team": 2, "roster": "galley:2"},
            ]),
            # Shore with invalid water_y
            dict(valid_base, map={"terrain": "shore", "width": 20, "height": 10, "water_y": 10}),
            # Custom map with blocked seat pos / unit on wall / wrong medium
            {
                "map": {"terrain": "custom", "rows": ["....", ".##.", "....", "~~~~"]},
                "seats": [
                    {"id": 1, "pos": [1.5, 1.5], "roster": "knight:1"},
                    {"id": 2, "pos": [0.5, 2.5], "roster": "pikeman:1"},
                ],
            },
            {
                "map": {"terrain": "custom", "rows": ["....", "....", "~~~~", "~~~~"]},
                "seats": [
                    {"id": 1, "units": [{"kind": "knight", "pos": [1.5, 2.5]}]},
                    {"id": 2, "units": [{"kind": "galley", "pos": [2.5, 2.5]}]},
                ],
            },
            # Overlapping fixed mobile units
            dict(valid_base, seats=[
                {"id": 1, "units": [
                    {"kind": "knight", "pos": [6.5, 6.5]},
                    {"kind": "knight", "pos": [6.6, 6.5]},
                ]},
                {"id": 2, "units": [{"kind": "pikeman", "pos": [20.5, 6.5]}]},
            ]),
            # Overlapping building and mobile unit
            dict(valid_base, seats=[
                {"id": 1, "units": [
                    {"kind": "tower", "pos": [8, 8]},
                    {"kind": "pikeman", "pos": [7.5, 7.5]},
                ]},
                {"id": 2, "units": [{"kind": "pikeman", "pos": [20.5, 8.5]}]},
            ]),
            # Invalid HP (too high or <= 0)
            dict(valid_base, seats=[
                {"id": 1, "units": [{"kind": "knight", "pos": [6.5, 6.5], "hp": 999}]},
                {"id": 2, "units": [{"kind": "pikeman", "pos": [20.5, 6.5]}]},
            ]),
            dict(valid_base, seats=[
                {"id": 1, "units": [{"kind": "knight", "pos": [6.5, 6.5], "hp": 0}]},
                {"id": 2, "units": [{"kind": "pikeman", "pos": [20.5, 6.5]}]},
            ]),
            # Map too small to fit formations without overlap
            {
                "map": {"terrain": "open", "width": 4, "height": 4},
                "seats": [
                    {"id": 1, "roster": "knight:12"},
                    {"id": 2, "roster": "knight:12"},
                ],
            },
            # Rotation with fixed-position units
            dict(valid_base, rotation=1, seats=[
                {"id": 1, "units": [{"kind": "knight", "pos": [6.5, 6.5]}]},
                {"id": 2, "units": [{"kind": "pikeman", "pos": [20.5, 6.5]}]},
            ]),
            # Bad jitter / unaligned interval
            dict(valid_base, jitter=0.5),
            dict(valid_base, hz=4, interval=0.3),
        ]
        for bad in bad_configs:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    setup(bad)

    def test_cli_json_report_traceability_custom_rules_and_no_overwrite(self):
        with TemporaryDirectory() as temp:
            tmp = Path(temp)
            out_single = tmp / "single.json"
            out_series = tmp / "series.json"
            rules_file = tmp / "custom_rules.json"
            data = Rules.load().export()
            data["types"]["champion"] = dict(data["types"]["knight"], hp=190, attack=16)
            rules_file.write_text(json.dumps(data), encoding="utf8")

            cfg_file = tmp / "custom_battle.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "schema": "sim.armies.v1",
                        "map": {"terrain": "open", "width": 32, "height": 20},
                        "limit_s": 90,
                        "seats": [
                            {"id": 5, "team": 1, "roster": "champion:2"},
                            {"id": 12, "team": 2, "roster": "militia:4"},
                        ],
                    }
                ),
                encoding="utf8",
            )

            args = [
                str(cfg_file),
                "--seed",
                "13",
                "--rules",
                str(rules_file),
                "--trace",
                "--output",
                str(out_single),
            ]
            main(args)
            report = json.loads(out_single.read_text(encoding="utf8"))
            self.assertEqual(report["status"], "win")
            self.assertEqual(report["winners"], [5])
            self.assertTrue(report["trace"])
            self.assertEqual(report["commands"]["invocation"]["seed"], 13)
            self.assertEqual(report["commands"]["invocation"]["argv"], args)
            self.assertEqual(report["commands"]["invocation"]["config_file"], str(cfg_file))

            # Refusing to overwrite existing output file.
            with redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as exc:
                    main(args)
            self.assertEqual(exc.exception.code, 2)
            self.assertEqual(json.loads(out_single.read_text(encoding="utf8")), report)

            # Series CLI with --pairs and --rotations.
            with redirect_stdout(StringIO()):
                main([str(EXAMPLES / "armies_2v1.json"), "--seed", "7", "--pairs", "1", "--rotations", "--output", str(out_series)])
            sweep = json.loads(out_series.read_text(encoding="utf8"))
            self.assertEqual(sweep["games"], 6)
            self.assertEqual(sweep["direction_disagreements"], 0)

    def test_auto_terrain_list_map_offset_units_and_integer_pos_mirror(self):
        # auto -> open, auto -> water, auto -> shore, and list shorthand -> custom
        w_land, _ = setup({"seats": [{"id": 1, "roster": "knight:1"}, {"id": 2, "roster": "militia:10"}]})
        self.assertTrue(all(set(r) == {"."} for r in w_land.grid.rows))
        _assert_no_overlap(self, w_land)

        w_sea, _ = setup({"seats": [{"id": 1, "roster": "galley:2"}, {"id": 2, "roster": "fire_ship:2"}]})
        self.assertTrue(all(set(r) == {"~"} for r in w_sea.grid.rows))
        _assert_no_overlap(self, w_sea)

        w_shore, _ = setup({
            "seats": [
                {"id": 1, "roster": "knight:2,galley:1"},
                {"id": 2, "roster": "pikeman:2,fire_ship:1"},
            ]
        })
        self.assertIn(".", "".join(w_shore.grid.rows))
        self.assertIn("~", "".join(w_shore.grid.rows))
        _assert_no_overlap(self, w_shore)

        # Custom list shorthand with integer x next to '#' wall under reverse=False/True
        rows = [".....#....", "..........", "..........", ".........."]
        cfg_int = {
            "map": rows,
            "limit_s": 30,
            "seats": [
                {"id": 1, "units": [{"kind": "knight", "pos": [4, 0.5], "hp": 50}]},
                {"id": 2, "units": [{"kind": "pikeman", "pos": [6, 0.5], "hp": 30}]},
            ],
        }
        a0, _ = setup(cfg_int, reverse=False)
        a1, _ = setup(cfg_int, reverse=True)
        for uid, u0 in a0.units.items():
            u1 = a1.units[uid]
            self.assertAlmostEqual(u0.x + u1.x, a0.grid.width)
            self.assertAlmostEqual(u0.y, u1.y)

        # Rotatable offset + unpositioned damaged units
        cfg_off = {
            "map": {"terrain": "open", "width": 36, "height": 28},
            "limit_s": 60,
            "seats": [
                {
                    "id": 1,
                    "pos": [8, 14],
                    "units": [
                        {"kind": "knight", "offset": [2.5, 0.5], "hp": 60},
                        {"kind": "archer", "hp": 20, "count": 2},
                    ],
                },
                {
                    "id": 2,
                    "pos": [28, 14],
                    "units": [{"kind": "pikeman", "offset": [2.5, 0.5], "hp": 40}],
                },
            ],
        }
        r0 = play(cfg_off, seed=2, rotation=1, reverse=False)
        r1 = play(cfg_off, seed=2, rotation=1, reverse=True)
        self.assertEqual(r0["status"], "win")
        self.assertEqual((r0["status"], r0["winners"], r0["teams"]), (r1["status"], r1["winners"], r1["teams"]))

    def test_eight_seat_match_settlement_and_mirror(self):
        cfg = {
            "schema": "sim.armies.v1",
            "map": {"terrain": "open"},
            "limit_s": 120,
            "seats": [
                {
                    "id": 10 + i * 3,
                    "team": i % 2,
                    "tactic": ("charge", "focus", "kite", "charge")[i % 4],
                    "roster": {"knight": 2, "archer": 1} if i % 2 == 0 else {"pikeman": 3, "crossbowman": 2},
                }
                for i in range(8)
            ],
        }
        w, _ = setup(cfg, seed=19)
        self.assertEqual(len(w.players), 8)
        _assert_no_overlap(self, w)
        a = play(cfg, seed=19)
        b = play(cfg, seed=19, reverse=True)
        self.assertEqual(a["status"], "win")
        self.assertEqual(a["commands"]["rejected"], 0)
        self.assertEqual((a["status"], a["winners"], a["teams"]), (b["status"], b["winners"], b["teams"]))

    def test_standalone_copy_of_sim_directory_runs_cli(self):
        sim_src = Path(__file__).resolve().parent.parent
        with TemporaryDirectory() as temp:
            dst = Path(temp) / "sim"
            shutil.copytree(sim_src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            proc = subprocess.run(
                [
                    sys.executable,
                    "-E",
                    "-S",
                    "-B",
                    "-m",
                    "sim.armies",
                    "sim/examples/armies_fortress.json",
                    "--seed",
                    "5",
                ],
                cwd=temp,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report["schema"], "sim.armies.report.v1")
            self.assertEqual(report["status"], "win")
            self.assertEqual(report["winners"], [4])


if __name__ == "__main__":
    unittest.main()
