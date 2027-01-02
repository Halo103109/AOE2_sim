"""Public checks for the self-play observer. No official source files required."""
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO
import json
import os
import unittest
from unittest import TestCase
from unittest.mock import patch

from sim import Grid, Order, Slot, World
from sim.economy import audit
from tools import standard_combat as runner


class StandardCombat(TestCase):
    def test_true_order_charge_spawn_and_starting_troop_separation(self):
        w = World(Grid.plain(48, 32), [Slot(1, age=2, stock=(0, 25, 45, 0)), Slot(2)], hz=2)
        w.spawn(1, "town_center", (5, 6))
        w.spawn(2, "town_center", (43, 24))
        site = w.spawn(1, "range", (10.5, 16.5))
        scout = w.spawn(1, "scout", (25.5, 16.5))
        target = w.spawn(2, "villager", (26.5, 16.5))
        ledger = runner.Evidence(w)
        start = len(w.events)
        rows = w.issue({1: [Order(site, "train", item="archer"),
                            Order(scout, "attack", w.contact_id(1, target))]})
        self.assertEqual([r[2] for r in rows], ["", ""])
        free = {1: (0,) * 4, 2: (0,) * 4}
        orders = w.events[start:]
        for bad in ([e for e in orders if e["event"] != "accepted"],
                    [dict(e, cost=(0, 0, 0, 0)) if e["event"] == "queued" else e for e in orders]):
            with self.assertRaises(runner.sp.CheckFailed):
                runner.Evidence(w).settle(w, bad, free)
        with self.assertRaisesRegex(runner.sp.CheckFailed, "spending"):
            runner.Evidence(w).settle(w, orders, free | {1: (0, 10, 0, 0)})
        ledger.settle(w, orders, free)
        self.assertEqual(ledger.first["paid/1"], [0, "archer", (0, 25, 45, 0)])
        while w.units[site].queue:
            self.assertLess(w.tick, 100)
            start = len(w.events)
            w.step()
            ledger.settle(w, w.events[start:], free | {1: (0, 25, 45, 0)})
        audit(w)
        uid, = ledger.recruits
        self.assertEqual(w.units[uid].kind, "archer")
        self.assertEqual(ledger.items[1]["trained/archer"], 1)
        self.assertGreater(ledger.items[1]["damage/army"], 0)
        self.assertEqual(ledger.items[1]["new/damage"], 0)

    def test_own_sight_range_and_hidden_target_are_distinct(self):
        for x, visible, in_range in ((12.5, 1, 1), (20.5, 1, 0), (38.5, 0, 0)):
            with self.subTest(x=x):
                w = World(Grid.plain(48, 32), [Slot(1, team=1), Slot(2), Slot(3, team=1)], hz=2)
                uid = w.spawn(1, "archer", (10.5, 16.5))
                w.spawn(1, "scout", (19.5, 15.5))
                w.spawn(3, "scout", (11.5, 15.5))
                w.spawn(2, "villager", (x, 16.5))
                expected = w.fork()
                counters = {1: Counter()}
                runner.opportunities(w, {uid}, counters)
                self.assertEqual(counters[1]["new/field_ticks"], 1)
                self.assertEqual(counters[1]["new/visible_ticks"], visible)
                self.assertEqual(counters[1]["new/range_ticks"], in_range)
                for game in (w, expected):
                    game.step()
                self.assertEqual(expected.checksum(), w.checksum())

    @unittest.skipUnless(os.getenv("AOE2_TEST_PROFILES"), "requires a verified local Build 188329")
    def test_feudal_controls_have_the_same_sight_and_population_in_both_directions(self):
        from pathlib import Path
        from sim import converted
        from tools import standard_pressure as pressure

        pair = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        book = {"systems": dict(pair.options["systems"], posture={"return_fire": True})}
        for n, spacing in pressure.CASES:
            for rev in (False, True):
                w, scouts, home = pressure.field(pair.rules, book, n, spacing, rev)
                view = w.observe(2)
                self.assertEqual((w.observe(1).pop, view.pop), (5, 16))
                self.assertEqual(view.stock, pressure.STOCK)
                self.assertEqual(sum(u.owner == 1 and u.kind == "scout" for u in view.visible), n)
                self.assertEqual([u.pos for u in view.own if u.kind == "town_center"], [home])
                self.assertFalse(any(u.kind == "spearman" for u in view.own))
                self.assertEqual(len(scouts), n)
                audit(w)
        with self.assertRaises(runner.sp.CheckFailed):
            pressure.field(pair.rules, book, 3, 6, False)

    def test_farm_arm_only_changes_the_direct_count_relative_to_combat(self):
        from sim.studio.packages import LocalAI

        package = LocalAI("probe", object(), "entry")
        pair = object()
        with patch.object(runner, "build_research") as build:
            runner.new(pair, package, "combat", 772)
            control = build.call_args
            runner.new(pair, package, "farms", 772)
            fields = build.call_args
            runner.new(pair, package, "groups", 772)
            groups = build.call_args
        self.assertEqual(groups.args, fields.args)
        self.assertEqual(groups.kwargs, dict(fields.kwargs, script_groups=True, script_priority_defaults=True))
        self.assertEqual(fields.args, control.args)
        self.assertNotIn("script_farm_counts", control.kwargs)
        self.assertEqual(fields.kwargs, dict(control.kwargs, script_farm_counts=True))
        self.assertTrue(all(fields.kwargs[key] for key in
                            ("posture", "return_fire", "building_guard", "castle_retarget")))
        self.assertEqual([s["difficulty"] for s in fields.args[0]["seats"]], ["standard", "standard"])

    def test_cli_refuses_wrong_identity_without_exporting_private_errors(self):
        args = ["--arm", "combat", "--seed", "771"]
        self.enterContext(patch.dict(os.environ, EXPECTED_STANDARD_COMBAT_ID="1" * 64))
        inputs = self.enterContext(patch.object(runner.sp, "inputs", return_value=(None, None, "2" * 64)))
        self.enterContext(patch.object(runner, "new"))
        self.enterContext(patch.object(runner, "check", return_value="3" * 64))
        play = self.enterContext(patch.object(runner, "play"))
        for issue, reason in ((None, "unapproved setup"), (ValueError("private name"), "input or execution")):
            inputs.side_effect = issue
            with redirect_stdout(StringIO()) as buf:
                self.assertEqual(runner.main(args), 2)
            self.assertEqual(json.loads(buf.getvalue())["error"], reason)
            self.assertNotIn("private name", buf.getvalue())
        play.assert_not_called()
