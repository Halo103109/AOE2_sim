"""No game package or saved battle needed."""
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from tools import standard_window as window
from tools import standard_response as response


class StandardWindow(TestCase):
    def service(self):
        bank = SimpleNamespace(failures=[], budget=[50, 0, 10, 20], sent={}, items=Counter(), used=7)
        return SimpleNamespace(bank=bank, escrow=[0]*4, view=SimpleNamespace(owner=1))

    @staticmethod
    def reject(s, f, verb, code, **kwargs):
        s.bank.failures.append((verb, str(code), "unit_off_tree"))
        return False

    def test_watches_only_actual_attempts_and_requires_precise_denial(self):
        s, counts = self.service(), Counter()
        call = window.watch(self.reject, counts)
        call(s, None, "train", 1741, check=True)
        call(s, None, "research", 1741)
        call(s, None, "train", 4)
        self.assertFalse(counts)
        self.assertFalse(call(s, None, "train", 1741))
        self.assertEqual(counts, {1: 1})
        with self.assertRaisesRegex(window.probe.CheckFailed, "reservation"):
            window.watch(lambda *a: False, counts)(s, None, "train", 1741)

    def test_detects_a_hidden_charge_or_occupied_slot(self):
        for modify in (lambda s: s.bank.budget.pop(), lambda s: s.bank.sent.update({4: None}),
                       lambda s: s.escrow.pop(), lambda s: s.bank.items.update(["villager"]),
                       lambda s: setattr(s.bank, "used", 8)):
            def broken(s, *a):
                modify(s)
                return self.reject(s, *a)

            with self.assertRaisesRegex(window.probe.CheckFailed, "reservation"):
                window.watch(broken, Counter())(self.service(), None, "train", 1741)

    def test_separate_bindings_require_prior_approval(self):
        def run(args):
            with redirect_stdout(StringIO()) as buf:
                status = window.main(args)
            return status, json.loads(buf.getvalue())

        with (patch.object(window.probe, "inputs", return_value=(None, None, "a"*64)),
              patch.object(window, "opening", side_effect=lambda pair, ai, flag: {"local": flag}),
              patch.object(window, "validate_research", side_effect=lambda b: b),
              patch.object(window, "measure") as call,
              patch.dict(os.environ, EXPECTED_STANDARD_WINDOW_ID="0"*64)):
            identities = set()
            for flags in ([], ["--barracks"], ["--lumber-builders"], ["--response"]):
                status, result = run(flags+["--identify"])
                self.assertEqual(status, 0)
                self.assertFalse(result["training_eligible"])
                self.assertFalse(result["calibrated"])
                identities.add(result["binding"])
                self.assertEqual(run(flags)[0], 2)
            self.assertEqual(len(identities), 4)
            call.assert_not_called()
        with patch.object(window.probe, "inputs", side_effect=ValueError("private contents")):
            status, result = run([])
            self.assertEqual(status, 2)
            self.assertNotIn("private", str(result))

    def test_counterfactual_only_adds_an_opposing_purchase(self):
        plan = [dict((tick, response.opponent(tick, n)) for tick in range(response.START, response.END, 2))
                for n in range(3)]
        for n, target in ((1, 2926), (2, 3068)):
            differences = [t for t in plan[n] if plan[n][t] != plan[n-1][t]]
            self.assertEqual(differences, [target])
            order, = plan[n][target]
            self.assertEqual((order.actor >> 32, order.verb, order.item), (1, "train", "scout"))
        self.assertTrue(all(o.actor >> 32 == 1 for commands in plan for batch in commands.values() for o in batch))

    def test_scout_reaction_needs_actual_completion_and_matching_stock(self):
        report = dict(scout_orders=1, balance=((210, 30, 260, 150), (0,)*4),
                      paid=[dict(tick=3312), dict(tick=3356)],
                      counts=[(2926, 2, 2, 0, 1), (2986, 3, 3, 0, 1), (3036, 3, 3, 1, 1)],
                      completed=[(3356, 2, "spearman", response.actor(2, 30))])
        response.check_case(report, 1)
        for change in (dict(completed=[]), dict(paid=[]), dict(balance=((210, 30, 260, 150), (0, 30, 0, 0))),
                       dict(counts=report["counts"][:2]), dict(scout_orders=2)):
            with self.subTest(change=change), self.assertRaises(window.probe.CheckFailed):
                response.check_case(report | change, 1)
