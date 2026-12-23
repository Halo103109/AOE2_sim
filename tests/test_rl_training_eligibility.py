"""Positive and negative evidence for the learning-data gate. No simulator or GPU run."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools import rl_training_eligibility as rl

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "rl_training_eligibility.json"
ALL = rl.HEADS


def fixture():
    return rl.loads(FIXTURE.read_bytes())


class Case(unittest.TestCase):
    def setUp(self):
        self.bundle = fixture()
        self.games, self.samples = self.bundle["games"], self.bundle["samples"]
        self.sample = self.samples[0]
        self.game = self.games[0]

    def codes(self, head, index=0):
        return rl.check(self.bundle)[index][head]

    def refused(self, code, heads=ALL, index=0):
        """The code appears for exactly these heads, and nothing refused is exported."""
        verdict = rl.check(self.bundle)[index]
        self.assertEqual([h for h in ALL if code in verdict[h]], [h for h in ALL if h in heads],
                         verdict)
        rows, audit = rl.export(self.bundle)
        for head in heads:
            self.assertNotIn(verdict["id"], [r["id"] for r in rows[head]])
            self.assertGreaterEqual(audit["heads"][head]["refusals"][code], 1)

    def both(self, name, value):
        """Change the recorded action's evidence and its anchored first branch together."""
        self.sample[name] = deepcopy(value)
        self.sample["fork"][0][name] = deepcopy(value)

    def ending(self, status, winners, game=0):
        terminal = dict(status=status, winners=winners, tick=4800)
        self.games[game]["terminal"] = terminal
        for sample in self.samples:
            if sample["game"] == self.games[game]["id"]:
                sample["fork"][0]["terminal"] = deepcopy(terminal)


class LegalTests(Case):
    def test_fixture_is_public_generator_output_and_fully_eligible(self):
        self.assertEqual(FIXTURE.read_bytes(), rl.dumps(rl.synthetic(17, 2)))
        self.assertEqual(len(self.samples), 8)
        for verdict in rl.check(self.bundle):
            self.assertEqual([verdict[h] for h in ALL], [[], [], []], verdict)

    def test_labels_come_only_from_the_decided_ending(self):
        rows, _ = rl.export(self.bundle)
        winners = self.game["terminal"]["winners"]
        for row, sample in zip(rows["value"][:2], self.samples[:2], strict=True):
            self.assertEqual(row["y"], float(sample["seat"] in winners))
        self.ending("draw", [])
        rows, _ = rl.export(self.bundle)
        self.assertEqual([r["y"] for r in rows["value"][:2]], [0.5, 0.5])

    def test_features_ignore_identity_and_split(self):
        before, _ = rl.export(self.bundle)
        for game in self.games:
            game["split"] = "dev"
        after, _ = rl.export(self.bundle)
        self.assertEqual([r["x"] for r in before["value"]], [r["x"] for r in after["value"]])

    def test_unpriced_command_is_policy_only(self):
        actor = self.sample["action"]["actor"]
        self.both("action", dict(actor=actor, verb="move", target=0, point=[3.0, 4.0], item=""))
        self.both("receipt", dict(actor=actor, verb="move", accepted=True, reason=""))
        self.both("payment", None)
        self.assertEqual(self.codes("policy"), [])
        self.assertEqual(self.codes("value"), [])
        self.refused("action_not_payable", ["q"])

    def test_build_and_renew_use_their_own_debit_events(self):
        actor, cost = self.sample["action"]["actor"], [0, 60, 0, 0]
        cases = (
            (dict(actor=actor, verb="build", target=0, point=[3.0, 4.0], item="farm"),
             dict(tick=400, event="foundation", actor=99, builder=actor, cost=cost)),
            (dict(actor=actor, verb="renew", target=77, point=None, item=""),
             dict(tick=400, event="reseeding", actor=77, owner=self.sample["seat"],
                  builder=actor, cost=cost)))
        for action, event in cases:
            with self.subTest(verb=action["verb"]):
                self.both("action", action)
                self.both("receipt", dict(actor=actor, verb=action["verb"], accepted=True, reason=""))
                self.both("payment", dict(trace="complete", events=[event]))
                self.assertEqual([self.codes(h) for h in ALL], [[], [], []])
        event["owner"] = 2
        self.both("payment", dict(trace="complete", events=[event]))
        self.refused("payment_foreign", ["policy", "q"])


class TerminalTests(Case):
    def test_undecided_games_have_no_outcome_label(self):
        for status, code in (("timeout", "terminal_timeout"), ("running", "terminal_pending")):
            with self.subTest(status=status):
                self.ending(status, [])
                self.refused(code, ["value", "q"])
                self.assertEqual(self.codes("policy"), [])

    def test_contradictory_endings(self):
        for status, winners in (("win", []), ("win", [1, 2]), ("win", [3]), ("timeout", [1]),
                                ("draw", [1]), ("win", [1, 1]), ("lost", [1]), ("win", [True])):
            with self.subTest(status=status, winners=winners):
                self.game["terminal"] = dict(status=status, winners=winners, tick=4800)
                self.refused("terminal_invalid")

    def test_partial_winning_side(self):
        self.game["teams"] = {"1": 1, "2": 2, "3": 1}
        self.game["terminal"]["winners"] = [1]
        self.refused("terminal_invalid")

    def test_sample_after_the_end(self):
        self.game["terminal"]["tick"] = 399
        self.refused("sample_after_terminal")


class ForkTests(Case):
    def branch(self):
        return self.sample["fork"][1]

    def test_missing_and_single(self):
        self.sample["fork"] = self.sample["fork"][:1]
        self.refused("fork_single", ["q"])
        self.sample["fork"] = None
        self.refused("fork_missing", ["q"])
        self.assertEqual(self.codes("value"), [])

    def test_partial_fork_never_labels_the_decided_branch(self):
        for status in ("timeout", "running"):
            with self.subTest(status=status):
                self.branch()["terminal"] = dict(status=status, winners=[], tick=4000)
                self.refused("fork_undecided", ["q"])

    def test_incomparable(self):
        for name, value in (("prefix", "0" * 64), ("continuation", "0" * 64), ("seed", 1)):
            with self.subTest(field=name):
                self.bundle = fixture()
                self.bundle["samples"][0]["fork"][1][name] = value
                self.refused("fork_incomparable", ["q"])

    def test_same_action_twice(self):
        self.sample["fork"][1] = deepcopy(self.sample["fork"][0])
        self.refused("fork_duplicate_action", ["q"])

    def test_factual_branch_must_be_the_recorded_game(self):
        self.sample["fork"].reverse()
        self.refused("fork_unanchored", ["q"])

    def test_unpaid_branch(self):
        self.branch()["payment"]["events"] = []
        self.refused("payment_missing", ["q"])

    def test_helped_or_approximate_branch(self):
        for name, value, code in (("assists", ["dispatch"], "assisted_dispatch"),
                                  ("executor", "teacher", "teacher_source"),
                                  ("approximations", ["x"], "simulation_approximate")):
            with self.subTest(field=name):
                self.bundle = fixture()
                self.bundle["samples"][0]["fork"][1][name] = value
                self.refused(code, ["q"])


class PaymentTests(Case):
    def edit(self, change):
        payment = deepcopy(self.sample["payment"])
        change(payment)
        self.both("payment", payment)

    def test_evidence(self):
        cases = {
            "payment_missing": lambda p: p["events"].clear(),
            "payment_duplicate": lambda p: p["events"].append(deepcopy(p["events"][0])),
            "payment_incomplete": lambda p: p.update(trace="partial"),
            "payment_mistimed": lambda p: p["events"][0].update(tick=401),
            "payment_empty": lambda p: p["events"][0].update(cost=[0, 0, 0, 0]),
            "payment_unaffordable": lambda p: p["events"][0].update(cost=[9999, 0, 0, 0]),
            "payment_foreign": lambda p: p["events"][0].update(actor=999),
            "payment_refunded": lambda p: p["events"].append(dict(
                tick=404, event="cancelled", actor=p["events"][0]["actor"],
                item=p["events"][0]["item"], refund=p["events"][0]["cost"])),
        }
        for code, change in cases.items():
            with self.subTest(code=code):
                self.bundle = fixture()
                self.sample = self.bundle["samples"][0]
                self.edit(change)
                verdict = rl.check(self.bundle)[0]
                self.assertIn(code, verdict["policy"])
                self.assertIn(code, verdict["q"])
        self.bundle = fixture()
        self.sample = self.bundle["samples"][0]
        self.both("payment", None)
        self.refused("payment_missing", ["policy", "q"])

    def test_one_debit_cannot_support_two_samples(self):
        copy = deepcopy(self.sample)
        copy["id"] = "another"
        self.samples.append(copy)
        self.refused("payment_reused")
        self.refused("sample_duplicate", index=len(self.samples) - 1)

    def test_receipts(self):
        actor = self.sample["action"]["actor"]
        for receipt, code in ((None, "receipt_missing"),
                              (dict(actor=actor, verb="train", accepted=False, reason="resources"),
                               "receipt_rejected"),
                              (dict(actor=actor, verb="build", accepted=True, reason=""),
                               "receipt_mismatch")):
            with self.subTest(code=code):
                self.both("receipt", receipt)
                self.refused(code, ["policy", "q"])

    def test_actor_outside_the_view(self):
        self.sample["visible"]["own"] = []
        self.refused("action_actor_unseen", ["policy", "q"])


class LeakageTests(Case):
    def test_hidden_fields_at_every_level(self):
        view = self.sample["visible"]
        for row in (view, view["own"][0], view["own"][0]["order"], view["visible"][0]):
            with self.subTest(fields=len(row)):
                row["opponent_stock"] = [1, 2, 3, 4]
                self.refused("observation_hidden_field")
                del row["opponent_stock"]

    def test_hidden_data_inside_an_allowed_field(self):
        self.sample["visible"]["visible"][0]["kind"] = {"queue": ["knight"]}
        self.refused("malformed")
        self.bundle = fixture()
        self.bundle["samples"][0]["visible"]["techs"] = [{"seat2": "secret"}]
        self.refused("malformed")

    def test_other_seat_or_referee_observation(self):
        self.sample["visible"], other = self.samples[1]["visible"], self.sample["visible"]
        self.refused("observation_seat")
        self.sample["visible"] = other
        self.sample["source"]["kind"] = "referee"
        self.refused("observation_source")

    def test_future_and_stale_facts(self):
        self.sample["visible"]["visible"][0]["tick"] = 401
        self.refused("observation_future")
        self.sample["visible"]["visible"][0]["tick"] = 400
        self.sample["tick"] = 401
        self.refused("observation_stale")

    def test_labels_in_the_input(self):
        self.sample["reward"] = 1
        self.refused("label_leak")
        del self.sample["reward"]
        self.sample["visible"]["winner"] = 1
        self.refused("label_leak")

    def test_teacher_assist_and_unknown_executor(self):
        for executor, code in (("teacher", "teacher_source"), ("assist", "assisted_dispatch"),
                               ("native", "executor_not_policy")):
            with self.subTest(executor=executor):
                self.sample["executor"] = executor
                self.refused(code)

    def test_one_helped_decision_taints_the_other_seat_outcome(self):
        self.sample["executor"] = "assist"
        self.refused("assisted_dispatch", ["value", "q"], index=1)

    def test_game_level_flags(self):
        for name, value, code in (("approximations", ["market"], "simulation_approximate"),
                                  ("assists", ["dispatch"], "assisted_dispatch"),
                                  ("sealed", True, "source_sealed"),
                                  ("origin", "engine", "provenance_unverified")):
            with self.subTest(field=name):
                self.bundle = fixture()
                self.bundle["games"][0][name] = value
                self.refused(code)


class PartitionTests(Case):
    def everyone(self, code):
        for verdict in rl.check(self.bundle):
            for head in ALL:
                self.assertIn(code, verdict[head])

    def test_pair_split_leak_refuses_both_sides(self):
        self.games[1]["split"] = next(s for s in rl.SPLITS if s != self.games[0]["split"])
        self.refused("split_leak_pair", index=0)
        self.refused("split_leak_pair", index=2)

    def test_seed_split_leak(self):
        for game, split in zip(self.games, ("train", "train", "dev", "dev"), strict=True):
            game.update(seed=5, split=split)
        self.everyone("split_leak_seed")

    def test_unassigned(self):
        self.game["split"] = None
        self.refused("split_unassigned")

    def test_repeated_side_and_missing_side(self):
        self.games[1]["side"] = 0
        self.refused("pair_duplicate")
        self.bundle = fixture()
        del self.bundle["games"][1]
        self.refused("pair_incomplete")
        self.refused("game_unknown", index=2)

    def test_same_match_under_a_second_pair_name(self):
        for a, b in ((0, 2), (1, 3)):
            for name in ("seed", "config", "split"):
                self.games[b][name] = self.games[a][name]
        self.everyone("pair_duplicate")

    def test_mismatched_pair_and_mixed_fingerprints(self):
        self.games[1]["config"] = "0" * 64
        self.refused("pair_mismatch")
        self.bundle = fixture()
        for game in self.bundle["games"][:2]:
            game["rules"] = "0" * 64
        self.everyone("fingerprint_mixed")

    def test_duplicate_or_malformed_game(self):
        self.games.append(deepcopy(self.game))
        self.refused("game_duplicate")
        self.games[-1]["seed"] = "17"
        self.refused("game_malformed")

    def test_assignment_keeps_components_whole_and_ignores_outcomes(self):
        games = rl.synthetic(3, 30)["games"]
        for i, game in enumerate(games):
            game["seed"] //= 3  # neighbouring pairs now share seeds
        first = [g["split"] for g in rl.assign_splits(games)]
        self.assertEqual(set(first), set(rl.SPLITS))
        for key in ("pair", "seed"):
            seen = {}
            for game in games:
                self.assertEqual(seen.setdefault(game[key], game["split"]), game["split"])
        for game in games:
            game["terminal"] = None
        self.assertEqual([g["split"] for g in rl.assign_splits(games[::-1])][::-1], first)


class ShapeTests(Case):
    def test_any_missing_field_fails_closed(self):
        for name in sorted(rl.SAMPLE_FIELDS):
            with self.subTest(sample=name):
                self.bundle = fixture()
                del self.bundle["samples"][0][name]
                self.assertTrue(all(self.codes(head) for head in ALL))
        for name in sorted(rl.GAME_FIELDS):
            with self.subTest(game=name):
                self.bundle = fixture()
                del self.bundle["games"][0][name]
                self.assertTrue(all(self.codes(head) for head in ALL))

    def test_arbitrary_values_refuse_instead_of_crashing(self):
        for value in (None, True, -1, 1.5, "x", [], [[]], {}, {"x": []}):
            for name in sorted(rl.SAMPLE_FIELDS - {"fork", "receipt", "payment", "id"}):
                with self.subTest(field=name, value=value):
                    self.bundle = fixture()
                    self.bundle["samples"][0][name] = value
                    self.assertTrue(all(self.codes(head) for head in ALL))
            for name in ("fork", "receipt", "payment"):
                with self.subTest(field=name, value=value):
                    self.bundle = fixture()
                    self.bundle["samples"][0][name] = value
                    self.assertTrue(self.codes("q"))
            for name in sorted(rl.GAME_FIELDS):
                if (name, value) in (("approximations", []), ("assists", []), ("engine", "x"),
                                     ("sealed", None)):
                    continue
                with self.subTest(game=name, value=value):
                    self.bundle = fixture()
                    self.bundle["games"][0][name] = value
                    self.assertTrue(all(self.codes(head) for head in ALL))
        self.bundle = dict(schema=rl.SCHEMA, games=[None, 3], samples=[None, []])
        self.assertTrue(all(self.codes(head) for head in ALL))


class ChainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = rl.smoke()

    def test_smoke_passes_reports_failures_and_claims_nothing(self):
        report = self.report
        self.assertEqual(report["status"], "PASS")
        self.assertTrue(all(report["replay"].values()))
        self.assertEqual(report["real_data"], {"status": "BLOCKED", "reason": "no_real_input"})
        self.assertEqual(set(report["refusals"]), {
            "assisted_dispatch", "fork_undecided", "payment_missing", "simulation_approximate",
            "terminal_timeout"})
        for head in ALL:
            entry = report["heads"][head]
            self.assertEqual(entry["eligible"], sum(entry["splits"].values()))
            self.assertLess(entry["eligible"], entry["samples"])

    def test_repeats_exactly_in_a_new_process(self):
        result = subprocess.run(
            [sys.executable, "-E", "-S", "-B", "-m", "tools.rl_training_eligibility", "smoke"],
            cwd=ROOT, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr[-600:])
        self.assertEqual(json.loads(result.stdout), self.report)

    def test_dev_split_never_reaches_the_model(self):
        rows, _ = rl.export(rl.synthetic())
        model = rl.fit(rows)
        for row in rows["value"]:
            if row["split"] == "dev":
                row["y"] = 1 - row["y"]
                row["x"] = [9.0] * len(row["x"])
        self.assertEqual(rl.fit(rows), model)

    def test_empty_split_blocks_instead_of_passing(self):
        rows, audit = rl.export(fixture())
        self.assertTrue(any(audit["heads"][h]["status"] == "BLOCKED" for h in ALL))
        self.assertEqual(rl.smoke(pairs=2)["status"], "FAIL")


class CommandTests(unittest.TestCase):
    def test_no_real_input_is_blocked(self):
        self.assertEqual(rl.inspect(None), (
            {"schema": rl.REPORT, "status": "BLOCKED", "reason": "no_real_input"}, 3))
        self.assertEqual(rl.inspect("does/not/exist.json")[1], 3)

    def test_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bundle.json"
            self.assertEqual(rl.main(["synth", "--output", str(path)]), 0)
            with self.assertRaises(FileExistsError):
                rl.main(["synth", "--output", str(path)])
            report, code = rl.inspect(path)
            self.assertEqual((report["status"], code), ("READY", 0))
            self.assertEqual(report["real_data"]["status"], "BLOCKED")
            real = rl.loads(path.read_bytes())
            for game in real["games"]:
                game["origin"] = "engine"
            path.write_bytes(rl.dumps(real))
            report, code = rl.inspect(path)
            self.assertEqual((report["status"], code), ("BLOCKED", 3))
            self.assertEqual(report["real_data"]["reason"], "provenance_unverified")
            self.assertEqual([report["heads"][h]["eligible"] for h in ALL], [0, 0, 0])
            path.write_bytes(path.read_bytes().replace(b'"engine"', b'"syntax"', 1))
            self.assertEqual(rl.inspect(path)[1], 2)
            path.write_bytes(b"{")
            self.assertEqual(rl.inspect(path)[1], 2)


if __name__ == "__main__":
    unittest.main()
