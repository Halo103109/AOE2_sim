"""Public fixtures for converted catalog pinning in long-window diagnostics."""
from contextlib import redirect_stderr
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from sim import converted
from sim.match import openings
from sim.per.host_match import Package
from sim.per.sources import MappingSource
from sim.rules import Rules, digest
from sim.tests.test_host_civs import toy
from tools import host_long_window_diagnostics as lw


class ProfileTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.base = self.root / "live-v1"
        self.base.mkdir()
        raw = Rules.load().export()
        raw["civilizations"] = {"example": {"effects": [
            dict(targets=["villager"], multiply=dict(hp=2))]}}
        self.rules = Rules.from_dict(raw)
        self.book = openings()
        data = toy()
        self.index = dict(data["index"], rules_sha256=self.rules.fingerprint)
        self.civs = dict(data["civilizations"], labels=data["labels"])
        self.write("rules", self.rules.export())
        self.write("openings", self.book)
        self.systems = {"test_system": {}}
        self.write("systems", self.systems)
        self.write("lookup", self.index)
        self.write("civilizations", self.civs)
        self.pin = converted.ProfilePin(188329, self.rules.fingerprint, digest(self.book),
                                        digest(self.systems), digest(self.index), digest(self.civs),
                                        "live-v1", "Synthetic long-window fixture")
        pins = mock.patch.multiple(converted, LIVE=self.rules.fingerprint, BOOK=digest(self.book),
                                   WEAPONS=digest(self.systems), INDEX=digest(self.index), CIVS=digest(self.civs),
                                   PROFILE_PINS=converted._registry(self.pin))
        pins.start()
        self.addCleanup(pins.stop)
        # Only the test catalog knows this civilization. Its unique unit is 1008.
        source = MappingSource({"tiny.per": b"(defrule (true) => (set-goal 1 my-unique-unit))\n"
                                               b"(defrule (goal 1 1008) => (resign))"})
        self.a = lw.Contender("a", package=Package(source, "tiny.per", civ="example"))
        self.b = lw.Contender("b")
        self.plan = lw.Plan(window_s=3, sample_s=1, wall_s=45)

    def write(self, name, value):
        (self.base / (name + ".json")).write_text(json.dumps(value), encoding="utf-8")

    def run_pair(self, **options):
        return lw.diagnose(self.a, self.b, self.plan, **options)

    def test_two_spawned_seats_use_pinned_tables_even_if_files_change(self):
        expected = converted.script_catalog(converted.load("match", self.root))[0]
        supervise = lw.supervise

        def after_pin(job):
            self.write("civilizations", {})
            self.write("lookup", {})
            return supervise(job)

        with mock.patch.object(lw, "supervise", after_pin):
            report = self.run_pair(profiles=self.root)
        self.assertEqual(report["config"]["catalog"], expected.digest)
        self.assertEqual(report["config_digest"], digest(report["config"]))
        self.assertFalse(report["training_eligible"])
        self.assertEqual([r["status"] for r in report["games"]], ["finished"] * 2)
        self.assertEqual([r["result"]["winner"] for r in report["games"]], ["b", "b"])
        self.assertNotIn("civilization_list", json.dumps(report))
        self.assertNotIn(self.root.name, json.dumps(report))

    def test_legacy_rules_only_cannot_resolve_custom_civilization(self):
        report = self.run_pair(rules=self.rules, book=self.book)
        self.assertNotIn("catalog", report["config"])
        self.assertEqual([(r["status"], r["error"]["seat"]) for r in report["games"]],
                         [("script_error", 1), ("script_error", 2)])

    def test_changed_bindings_alone_change_input_digest(self):
        before = self.run_pair(profiles=self.root)
        self.civs["civilization_list"][8]["unique_unit_id"] += 1
        self.write("civilizations", self.civs)
        row = replace(self.pin, civilizations_sha256=digest(self.civs))
        with mock.patch.multiple(converted, CIVS=digest(self.civs), PROFILE_PINS=converted._registry(row)):
            after = self.run_pair(profiles=self.root)
        self.assertEqual(before["config"]["rules"], after["config"]["rules"])
        self.assertNotEqual(before["config"]["catalog"], after["config"]["catalog"])
        self.assertNotEqual(before["config_digest"], after["config_digest"])
        self.assertEqual(after["summary"]["statuses"]["unresolved"], 2)

    def test_invalid_tables_are_refused_before_either_leg_without_path_disclosure(self):
        with mock.patch.object(lw, "supervise") as worker:
            for name in ("rules", "openings", "systems", "lookup", "civilizations"):
                path = self.base / (name + ".json")
                original = path.read_bytes()
                for invalid in (None, b"{}", b"PRIVATE_CONTENT"):
                    with self.subTest(name=name, invalid=invalid):
                        if invalid is None:
                            path.unlink()
                        else:
                            path.write_bytes(invalid)
                        with self.assertRaises(lw.UsageError) as caught:
                            self.run_pair(profiles=self.root)
                        self.assertNotIn(self.root.name, str(caught.exception))
                        self.assertNotIn("PRIVATE_CONTENT", str(caught.exception))
                path.write_bytes(original)
            worker.assert_not_called()

    def test_index_for_a_different_ruleset_is_not_accepted(self):
        changed = dict(self.index, rules_sha256=Rules.load().fingerprint)
        self.write("lookup", changed)
        with mock.patch.object(converted, "INDEX", digest(changed)), mock.patch.object(lw, "supervise") as worker:
            with self.assertRaises(lw.UsageError):
                self.run_pair(profiles=self.root)
            worker.assert_not_called()

    def test_no_reference_catalog_after_a_verified_file_disappears(self):
        pair = converted.load("match", self.root)
        (self.base / "civilizations.json").unlink()
        with self.assertRaisesRegex(ValueError, "缺少转换档"):
            converted.script_catalog(pair)
        for mode in ("match", "arena"):
            with self.assertRaisesRegex(ValueError, "缺少转换档"):
                converted.load(mode, self.root)

    def test_profile_excludes_individual_overrides_in_python_and_cli(self):
        with mock.patch.object(lw, "supervise") as worker:
            for key, value in (("rules", self.rules), ("book", self.book)):
                with self.assertRaises(lw.UsageError):
                    self.run_pair(profiles=self.root, **{key: value})
            for flag in ("--rules", "--openings"):
                error = StringIO()
                with redirect_stderr(error), self.assertRaises(SystemExit) as caught:
                    lw.main(["--profiles", str(self.root), flag, "PRIVATE_PATH", "--stdout-only"])
                self.assertEqual(caught.exception.code, 2)
                self.assertNotIn("PRIVATE_PATH", error.getvalue())
                self.assertNotIn(self.root.name, error.getvalue())
            worker.assert_not_called()


if __name__ == "__main__":
    unittest.main()
