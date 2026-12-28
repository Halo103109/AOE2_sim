"""Offline comparison tool. No data or script installation required."""

from contextlib import redirect_stdout
from copy import deepcopy
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from tools import compare_map_seats as duel


class MapComparisonTests(TestCase):
    def test_import_is_a_dry_run_even_without_an_external_ai_registry(self):
        with TemporaryDirectory() as root, redirect_stdout(io.StringIO()):
            args = duel.arguments(
                ["--file", "map.aoe2record", "--ai", "immortal,builtin", "--output-root", root]
            )
            with (
                patch.dict("os.environ", {"AOE2_STUDIO_AI": ""}),
                patch.object(duel.subprocess, "run") as run,
            ):
                run.return_value.returncode = 0
                run.return_value.stdout = (
                    b'{"trainingEligible":false,"id":"x","blocked":false,"slots":[1,2],'
                    b'"name":"map","width":120,"height":120}'
                )
                duel.run(args)
                self.assertEqual(run.call_count, 2)
                self.assertTrue(all("--builtin-only" in call.args[0] for call in run.call_args_list))
                self.assertFalse(any("play" in call.args[0] for call in run.call_args_list))
            (folder,) = Path(root).iterdir()
            self.assertTrue((folder / "card.json").is_file())
            self.assertFalse((folder / "verified.json").exists())

    def test_editor_order_is_only_a_generation_argument(self):
        for source in (["--file", "one.aoe2scenario"], ["--file", "one.aoe2record"],
                       ["--map-id", "1"*64, "--library", "old"]):
            with self.assertRaisesRegex(ValueError, "仅 RMS"):
                duel.arguments([*source, "--ai", "builtin,builtin", "--editor-order"])
        for flag in ([], ["--editor-order"]):
            args = duel.arguments(["--file", "map.rms", "--ai", "builtin,builtin", *flag])
            cli = Mock()
            duel.acquire(args, None, cli)
            self.assertEqual(cli.call_args.args, ("card", "import", Path("map.rms"), *flag))

    def test_unsupported_layout_stops_before_start(self):
        with TemporaryDirectory() as root, redirect_stdout(io.StringIO()):
            args = duel.arguments(
                ["--file", "map.rms", "--ai", "builtin,builtin", "--ack-diagnostic", "--output-root", root]
            )
            with patch.object(duel.subprocess, "run") as run:
                run.return_value.returncode = 0
                run.return_value.stdout = (
                    b'{"trainingEligible":false,"id":"x","blocked":true,"slots":[],'
                    b'"name":"map","width":120,"height":120}'
                )
                with self.assertRaisesRegex(ValueError, "未运行"):
                    duel.run(args)
                self.assertEqual(run.call_count, 1)

    def test_swap_checks_the_fixed_seats_and_unswapped_controllers(self):
        a = dict(
            trainingEligible=False,
            mapKey="m",
            initial="w",
            simulationSeed=77,
            reverse=False,
            rules="r",
            resourceOrder=["food"],
            players={
                str(k): dict(
                    civ=str(k),
                    team=0,
                    initialView={"resources": k},
                    ai=ai,
                    strategy="default",
                    woodScout=False,
                    foodScout=False,
                )
                for k, ai in enumerate(("a", "b", "c"), 1)
            },
        )
        b = deepcopy(a)
        b["players"]["2"]["ai"], b["players"]["3"]["ai"] = "c", "b"
        duel.verify_swap(a, b, "m", "a,b,c", 3, 2, 3)
        with self.assertRaises(ValueError):
            duel.verify_swap(a, dict(b, effectiveRules="changed"), "m", "a,b,c", 3, 2, 3)
        for field in ("team", "initialView", "civ", "ai", "woodScout", "foodScout", "strategy"):
            other = deepcopy(b)
            other["players"]["1"][field] = "changed"
            with self.subTest(field=field), self.assertRaises(ValueError):
                duel.verify_swap(a, other, "m", "a,b,c", 3, 2, 3)

        a["players"]["2"]["ai"] = a["players"]["3"]["ai"] = "builtin"
        a["players"]["3"]["foodScout"] = True
        b = deepcopy(a)
        with self.assertRaises(ValueError):
            duel.verify_swap(a, b, "m", "a,builtin,builtin", 3, 2, 3)
        b["players"]["2"]["foodScout"], b["players"]["3"]["foodScout"] = True, False
        duel.verify_swap(a, b, "m", "a,builtin,builtin", 3, 2, 3)

    def test_scout_flags_on_builtin_seats_only(self):
        ais = "builtin,script,builtin"
        self.assertEqual(duel.scout_ids("3,1", ais), [3, 1])
        self.assertEqual(duel.scout_ids(None, ais), [])
        for raw in ("1,3,1", "0", "2", "4", "3,", "food", "1,2"):
            with self.assertRaisesRegex(ValueError, "侦察"):
                duel.scout_ids(raw, ais)

    def test_recovery_is_checked_beyond_the_world_hash(self):
        actor = dict(
            ai="a",
            strategy="b",
            civ="c",
            team=0,
            script="",
            age=1,
            orders=3,
            decisions=5,
            units=4,
            woodScout=False,
            foodScout=False,
            stock=[30],
            totals={"delivered": [50]},
            cargo=[0],
            explored=21,
            knownTrees=3,
            rejected=0,
            approximateCalls=0,
        )
        a = dict(
            initial="i",
            mapKey="m",
            rules="r",
            simulationSeed=4,
            tick=128,
            outcome=None,
            checksum="w",
            orderedEvents="o",
            events={},
            eventsAfterTick=64,
            eventsChecked=4,
            state="full",
            resourceOrder=["food"],
            trainingEligible=False,
            players={"1": actor},
        )
        b = deepcopy(a)
        b.update(fromTick=64)
        duel.verify_recovery(a, b, "forward")
        a["checkedBlocks"] = b["checkedBlocks"] = {"unassigned": 0, "seats": {"1": {"events": 2}}}
        duel.verify_recovery(a, b, "forward")
        row = dict(units=dict(orders=3, moved=1, distance=1.5), livestock=dict(orders=2, moved=1, distance=0.5))
        x, y = deepcopy(a), deepcopy(b)
        x["checkedMovement"] = {"1": deepcopy(row)}
        y["checkedMovement"] = {"1": deepcopy(row)}
        x["players"]["1"]["interval"] = {"movement": {"units": {"orders": 8}}}
        y["players"]["1"]["interval"] = {"movement": deepcopy(row)}
        duel.verify_recovery(x, y, "forward")
        for altered in (None, {}, {"1": {"livestock": {"orders": 0}}}):
            with self.subTest(altered=altered), self.assertRaises(ValueError):
                duel.verify_recovery(x, {**y, "checkedMovement": altered}, "forward")
        with self.assertRaises(ValueError):
            duel.verify_recovery(x, b, "forward")
        y["players"]["1"]["interval"]["movement"]["livestock"]["orders"] += 1
        with self.assertRaises(ValueError):
            duel.verify_recovery(x, y, "forward")
        for changed in (None, {"unassigned": 1}, {}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                duel.verify_recovery(a, {**b, "checkedBlocks": changed}, "forward")
        for key in ("fromTick", "orderedEvents", "state", "trainingEligible", "simulationSeed", "effectiveRules"):
            with self.subTest(field=key), self.assertRaises(ValueError):
                duel.verify_recovery(a, {**b, key: "different"}, "forward")
        for key in ("rejected", "orders", "stock", "totals", "cargo", "woodScout", "foodScout"):
            with self.subTest(field=key), self.assertRaises(ValueError):
                duel.verify_recovery(a, {**b, "players": {"1": {**actor, key: "different"}}}, "forward")

    def test_empty_and_partial_ledgers_keep_cargo_separate(self):
        empty = [0] * 4
        for totals, held in (({}, 0), ({"collected": [85, 0, 0, 0]}, 85)):
            row = {"totals": totals, "cargo": [held, 0, 0, 0]}
            original = deepcopy(row)
            columns = duel.ledger_columns(row)
            self.assertEqual(columns["collected"], row["cargo"])
            self.assertEqual(columns["delivered"], empty)
            self.assertEqual(columns["spent"], empty)
            self.assertEqual(columns["lost"], empty)
            self.assertEqual(row, original)
        posted = dict(collected=[15, 0, 0, 0], delivered=[10, 0, 0, 0], lost=[2, 0, 0, 0])
        self.assertEqual(duel.ledger_columns(dict(totals=posted, cargo=[3, 0, 0, 0]))["lost"][0], 2)
        for held in (empty, [3], None, [3, 0, 0, True], [3, -1, 0, 0]):
            with self.subTest(held=held), self.assertRaises(ValueError):
                duel.ledger_columns(dict(totals=posted, cargo=held))
        for bad in (None, [], {"spent": None}, {"collected": []}, {"delivered": [1, 0, 0, 0]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                duel.ledger_columns(dict(totals=bad, cargo=empty))

    def test_untrusted_display_fields_are_escaped_in_csv(self):
        for v in ("=1+2", " +1", "@Sheet", "\t-formula"):
            self.assertEqual(duel.spreadsheet(v), "'" + v)
        self.assertEqual(duel.spreadsheet(-3), -3)
