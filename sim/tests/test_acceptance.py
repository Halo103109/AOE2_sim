"""Small portable checks. The 70-minute experiment is a separate explicit command."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from sim import acceptance as ac


class TestAcceptance(unittest.TestCase):
    def test_explicit_timeout_and_early_sample(self):
        profiles = ac.inputs()
        rows = list(ac.matches(17, 3, False, profiles))
        self.assertEqual([len(row["players"]) for row in rows], [2, 3, 2, 3])
        for r in rows:
            self.assertEqual((r["status"], r["seconds"]), ("timeout", 3))
            self.assertFalse(r["winners"])
            self.assertTrue(r["reconciliation"]["ok"])
            self.assertEqual(r["rules"], profiles["rules"].fingerprint)
            self.assertEqual(r["transport"]["voyages"], 0)
        evidence = ac.coverage(rows)
        self.assertFalse(evidence["island_transport"])
        self.assertFalse(evidence["open.researched"])

    def test_only_a_proven_crossing_counts(self):
        row = dict(mode="match", config={"terrain": "islands"}, counts={"unloaded": 21},
                   players={}, transport={"outcomes": {"same_island": 2, "unknown": 3}})
        self.assertFalse(ac.coverage([row])["island_transport"])
        row["transport"]["outcomes"]["cross_island"] = 1
        self.assertTrue(ac.coverage([row])["island_transport"])
        row["config"]["terrain"] = "coast"
        self.assertFalse(ac.coverage([row])["island_transport"])

    def test_replay_and_independent_team_decisions(self):
        result = ac.seats(17)
        self.assertEqual(result["fork_reason"], "resign")
        self.assertEqual(result["controlled_fork"]["winners"], (1, 2))
        self.assertEqual(len(result["frames"]), 3)
        self.assertEqual(len(set(result["frames"].values())), 1)
        self.assertTrue(all(n >= 1 for n in result["produced"].values()))

    def test_invalid_invocation_cannot_replace_results(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "previous.json"
            path.write_text("retained", encoding="utf8")
            for flags in (["--output", str(path)], ["--workers", "1"], ["--seed", "-1"],
                          ["--seconds", "0"], ["--rules", str(path)], ["--openings", str(path)]):
                with self.subTest(args=flags), redirect_stderr(StringIO()):
                    with self.assertRaises(SystemExit) as stop:
                        ac.main(flags)
                    self.assertEqual(stop.exception.code, 2)
            self.assertEqual(path.read_text(encoding="utf8"), "retained")

    def test_unusable_output_is_refused_before_any_match(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            plain = root / "plain"
            plain.write_text("retained", encoding="utf8")
            cases = [["--output", str(p)] for p in (plain, root, plain / "x.json", plain / "a" / "x.json",
                                                   root / ("n" * 5000), root / "nul\0.json")]
            cases.append(["--data-dir", str(plain)])
            for flags in cases:
                with self.subTest(args=[f[-20:] for f in flags]), redirect_stderr(StringIO()), \
                        patch.object(ac, "validate", side_effect=AssertionError("matches started")):
                    with self.assertRaises(SystemExit) as stop:
                        ac.main(flags)
                    self.assertEqual(stop.exception.code, 2)
            with redirect_stderr(StringIO()), patch.object(ac.os, "access", return_value=False), \
                    patch.object(ac, "validate", side_effect=AssertionError("matches started")):
                with self.assertRaises(SystemExit):
                    ac.main(["--output", str(root / "new" / "x.json")])
            self.assertEqual([p.name for p in root.iterdir()], ["plain"])
            self.assertEqual(plain.read_text(encoding="utf8"), "retained")

    def test_a_late_write_failure_prints_the_result_and_overwrites_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "result.json"

            def meanwhile(*args, **options):
                target.write_text("someone else", encoding="utf8")
                return {"ok": True, "rows": []}

            out = StringIO()
            with redirect_stdout(out), redirect_stderr(StringIO()), patch.object(ac, "validate", meanwhile):
                with self.assertRaises(SystemExit) as stop:
                    ac.main(["--output", str(target)])
            self.assertEqual(stop.exception.code, 2)
            self.assertEqual(json.loads(out.getvalue()), {"ok": True, "rows": []})
            self.assertEqual(target.read_text(encoding="utf8"), "someone else")

    def test_mirror_summary_detects_actual_account_changes(self):
        from copy import deepcopy
        rows = list(ac.matches(17, 3, False, ac.inputs()))
        other = deepcopy(rows)
        for r in other:
            r["reverse"] = True
        self.assertTrue(all(p["equal"] for p in ac.pairs(rows + other)))
        other[0]["counts"]["damage"] = 1
        other[1]["players"]["1"]["age"] = 4
        other[2]["transport"]["outcomes"]["cross_island"] = 3
        other[3]["tick"] += 1
        self.assertEqual([x["changed"] for x in ac.pairs(rows + other)],
                         [["counts"], ["players"], ["voyages"], ["tick"]])
        with self.assertRaises(ValueError):
            list(ac.pairs(rows + other[:-1]))
        with self.assertRaises(AssertionError):
            list(ac.pairs(rows + other[::-1]))

    def test_end_to_end_cli_writes_a_compact_report(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stderr(StringIO()):
            target = Path(tmp)/"result.json"
            code = ac.main(["--summary", "--seconds", "3", "--strict-mirror", "--output", str(target)])
            result = json.loads(target.read_text(encoding="utf8"))
            self.assertEqual(code, 0)
            self.assertTrue(result["ok"])
            self.assertFalse(result["full"])
            self.assertTrue(result["strict_mirror"])
            self.assertEqual(len(result["pairs"]), 8)
            self.assertTrue(all(p["equal"] for p in result["pairs"]))
            self.assertTrue(all("players" not in r and r["reconciled"] for r in result["rows"]))
