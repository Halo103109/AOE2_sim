from contextlib import chdir, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import Rules, output
from sim.__main__ import main
from sim.viewer.__main__ import main as viewer_main

ARENA = ["arena", "--left", "knight:2", "--right", "pikeman:3", "--seconds", "20", "--seed", "17"]


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(chdir(self.root))
        self.enterContext(patch.object(os, "environ", dict(os.environ)))
        os.environ.pop(output.KEY, None)
        self.enterContext(redirect_stderr(io.StringIO()))
        self.console = self.enterContext(redirect_stdout(io.StringIO()))

    def test_default_archive_stdout_and_fresh_names(self):
        main(ARENA)
        first, = self.root.glob("data/simulations/arena/*.json")
        self.assertEqual(first.read_text(encoding="utf8"), self.console.getvalue())
        self.assertGreater(json.loads(first.read_bytes())["events"]["damage"], 0)
        main(ARENA)
        self.assertEqual(len(list(first.parent.iterdir())), 2)

    def test_only_results_are_saved(self):
        Rules.load()
        main(["list"])
        main(ARENA + ["--stdout-only"])
        self.assertFalse((self.root / "data").exists())
        main(["match", "--teams", "1,1,2", "--strategies", "rush,balanced,boom", "--seconds", "3"])
        record, = self.root.glob("data/simulations/match/*.json")
        self.assertEqual(len(json.loads(record.read_bytes())["players"]), 3)

    def test_dotenv_environment_flag_and_explicit_file(self):
        (self.root / ".env").write_text('# unrelated items are ignored\nSECRET=unused\n'
                                       'AOE2_DATA_DIR = "local folder"\n', encoding="utf-8-sig")
        main(ARENA)
        self.assertEqual(len(list(self.root.glob("local folder/simulations/arena/*.json"))), 1)
        os.environ[output.KEY] = "environment"
        main(ARENA)
        self.assertEqual(len(list(self.root.glob("environment/simulations/arena/*.json"))), 1)
        main(ARENA + ["--data-dir", "other"])
        self.assertEqual(len(list(self.root.glob("other/simulations/arena/*.json"))), 1)
        target = self.root / "custom" / "m.json"
        main(ARENA + ["--output", str(target)])
        before = target.read_bytes()
        with self.assertRaises(SystemExit):
            main(ARENA + ["--output", str(target)])
        self.assertEqual(before, target.read_bytes())
        self.assertEqual(len(list(self.root.rglob("*.json"))), 4)
        self.assertFalse((self.root / "data").exists())

    def test_no_evaluation_or_spurious_directory(self):
        (self.root / ".env").write_text('AOE2_DATA_DIR="broken\n', encoding="utf8")
        with self.assertRaises(SystemExit):
            main(ARENA)
        main(ARENA + ["--output", "manual.json"])
        with self.assertRaises(SystemExit):
            main(ARENA + ["--output", "duplicate.json", "--data-dir", "ambiguous"])
        self.assertEqual({p.name for p in self.root.iterdir()}, {".env", "manual.json"})

    def test_viewer_has_automatic_name(self):
        viewer_main(ARENA)
        page, = self.root.glob("data/simulations/viewer/*.html")
        self.assertIn("<!doctype html>", page.read_text(encoding="utf8").lower())
