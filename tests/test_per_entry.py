"""Check-only CLI, real short interface run and transactional session copies."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from sim.match import Match
from sim.per import ScriptError, for_match, parse
from sim.per.__main__ import arguments, execute
from sim.session import Session


class EntryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "local.per"
        self.source.write_text("(defrule (can-train 83) => (train 83))", encoding="utf8")

    def check(self, *argv):
        return execute(arguments().parse_args(argv))

    def test_no_execution_unless_explicit_seconds_and_partial_opt_in(self):
        self.source.write_text('(defrule (true) => (chat-to-player 1 "log"))', encoding="utf8")
        args = ["--seat", "2=" + str(self.source)]
        data = self.check(*args)
        self.assertEqual(data["mode"], "check")
        self.assertTrue(data["seats"]["2"]["requires_allow_partial"])
        self.assertNotIn("summary", data["seats"]["2"])
        with self.assertRaises(ScriptError):
            self.check(*args, "--seconds", "1")
        for value in ("0", "-1", "121"):
            with self.assertRaises(ValueError):
                self.check(*args, "--seconds", value, "--allow-partial")
        data = self.check(*args, "--seconds", "1", "--allow-partial", "--no-auto-gather")
        self.assertEqual(data["seats"]["2"]["accepted"], {})

    def test_exact_member_pin_and_ignored_sibling(self):
        archive = self.root / "test.zip"
        with ZipFile(archive, "w") as z:
            z.write(self.source, "seat.per")
            z.writestr("other.per", "(load ignored)")
        digest = sha256(archive.read_bytes()).hexdigest()
        args = ["--seat", f"3={archive}!seat.per", "--teams", "8,8,4", "--humans", "1,2"]
        with self.assertRaisesRegex(ValueError, "mismatch"):
            self.check(*args, "--archive-sha256", "f" * 64)
        data = self.check(*args, "--archive-sha256", digest, "--seconds", "40", "--numbers", "3,1,2",
                          "--no-auto-gather")
        self.assertEqual(data["idle"], [1, 2])
        self.assertEqual(data["numbers"], {1: 3, 2: 1, 3: 2})
        seat = data["seats"]["3"]
        self.assertEqual(seat["source_sha256"], sha256(self.source.read_bytes()).hexdigest())
        self.assertEqual(seat["summary"]["produced"]["villager"], 1)
        self.assertFalse(seat["rejected"])
        with self.assertRaises(ValueError):
            self.check("--seat", f"1={archive}!absent.per")

    def test_multiple_controllers_custom_match_and_aliases(self):
        cfg = self.root / "settings.json"
        cfg.write_text(json.dumps(dict(teams=[None, None, None], rotation=2, ages=[2, 1, 3])), encoding="utf8")
        names = self.root / "aliases.json"
        names.write_text('{"artisan":"villager"}', encoding="utf8")
        self.source.write_text("(defrule (can-train artisan) => (train artisan))", encoding="utf8")
        args = ["--seat", f"1={self.source}", "--seat", f"3={self.source}", "--config", str(cfg),
                "--aliases", str(names), "--seconds", "1", "--reverse"]
        report = self.check(*args)
        self.assertEqual(report["idle"], [2])
        for seat in ("1", "3"):
            self.assertEqual(report["seats"][seat]["accepted"]["train"], 1)
        with self.assertRaises(ValueError):
            self.check(*args, "--seat", f"3={self.source}")
        with self.assertRaises(ValueError):
            self.check(*args, "--humans", "1")

    def test_session_fork_replay_and_independent_memory(self):
        cfg = Match(teams=(7, 7, 2), limit_s=30)
        p = parse("""
            (defrule (true) => (up-modify-goal 6 c:+ 1))
            (defrule (goal 6 2) (can-train villager) => (train villager))
        """)
        ai = for_match(p, cfg, 3, auto_gather=False, humans=(1, 2))
        game = Session.match(cfg, manual=(1, 2), policies={3: ai})
        game.step({1: [], 2: []})
        self.assertFalse(game.frame(3).orders)
        fork = game.fork()
        game.step({1: [], 2: []})
        self.assertEqual(game.frame(3).orders[0].verb, "train")
        self.assertTrue(game.receipts(3)[0].accepted)
        self.assertFalse(fork.frame(3).orders)
        fork.step({1: [], 2: []})
        self.assertEqual(game.frame(3), fork.frame(3))
        restored = Session.loads(game.dumps(), expected=game.checksum)
        self.assertEqual(restored.frame(3), game.frame(3))
        self.assertFalse(ai.goals)
        ai(game.observe(3))
        clone = deepcopy(ai)
        clone.goals[6] += 4
        self.assertEqual(ai.goals, {6: 1})
        self.assertIs(clone.program, p)
