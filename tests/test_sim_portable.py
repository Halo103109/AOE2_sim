"""A separate Python process must have no project or third-party imports available."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class PortableTests(unittest.TestCase):
    def test_only_sim_in_an_empty_directory(self):
        src = Path(__file__).resolve().parents[1] / "sim"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(src, root / "sim", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

            def launch(*args):
                result = subprocess.run([sys.executable, "-E", "-S", "-B", "-m", *args],
                                        cwd=root, capture_output=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr[-600:])
                return json.loads(result.stdout)

            arena = launch("sim", "arena", "--left", "knight:4,archer:2", "--right", "pikeman:6")
            game = launch("sim", "match", "--terrain", "coast", "--teams", "1,1,2",
                          "--strategies", "rush,balanced,boom", "--seconds", "60")
            shore = launch("sim", "scenario", "sim/examples/shore.json")
            self.assertEqual(len(game["players"]), 3)
            self.assertEqual(shore["fingerprint"], game["fingerprint"])
            self.assertEqual(arena["fingerprint"], game["fingerprint"])
            self.assertGreater(arena["events"]["damage"], 0)
            self.assertGreater(game["events"]["delivery"], 0)
            verified = launch("sim.batch", "--workers", "2", "--repeats", "1",
                              "--verify", "--output", "runs.json")
            self.assertTrue(verified["comparison"]["all_match"])
            self.assertEqual(verified["comparison"]["counts"], {"match": 8})
