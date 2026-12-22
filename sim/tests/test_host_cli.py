from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from sim.per.host import main


class CliTests(TestCase):
    def probe(self, mode, source):
        output = StringIO()
        with TemporaryDirectory() as temp, redirect_stdout(output):
            (Path(temp) / "test.per").write_text(source, encoding="utf-8")
            code = main([mode, temp, "test.per", "--define", "DE-AVAILABLE"])
        data = json.loads(output.getvalue())
        self.assertEqual(code == 0, data["ok"])
        self.assertNotIn("secret text", output.getvalue())
        return data

    def test_static_and_runtime_gaps_are_separate(self):
        src = """(defrule (false) => (unsupported 2))
(defrule (true) => (nonsense "secret text"))
(defrule (true) => (xs-script-call "Unknown"))
(defrule (true) => (set-goal 1))"""
        report = self.probe("inspect", src)
        self.assertEqual([d["first_rule"] for d in report["gaps"]], [0, 1, 2, 3])
        self.assertEqual(report["gaps"][2]["reason"], "unresolved XS Unknown")
        attempt = self.probe("isolated", src)
        self.assertFalse(attempt["ok"])
        self.assertIn("test.per:2 #1 nonsense", attempt["error"])

    def test_succeeds_with_registers_only(self):
        result = self.probe("isolated", "(defrule (true) => (set-goal 1 7))")
        self.assertEqual((result["ok"], result["steps"], result["fired"]), (True, 1, 1))
