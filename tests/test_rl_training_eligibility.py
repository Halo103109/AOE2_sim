"""Replay-derived evidence, its refusals and an optional check against AOE2_BOT's own code.

Set AOE2_BOT_ROOT to a checkout to run the handoff tests. They are skipped otherwise.
"""
from __future__ import annotations

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from sim import Order, Rules, scenario
from sim.arena import Arena, Army
from sim.match import Match, openings
from sim.session import ReplayError, Session
from tools import rl_training_eligibility as rl

ROOT = Path(__file__).resolve().parents[1]
BOT = os.environ.get("AOE2_BOT_ROOT")
OPTIONS = dict(family="public-raid-29", origins=rl.scene_origins())
_CACHE = {}


def group(foes=("ram", "scout"), seed=29, mirror=False):
    """Three sibling archives and exports. Shared read-only across tests."""
    key = foes, seed, mirror
    if key not in _CACHE:
        blobs = rl.scene_branches(foes, seed=seed, mirror=mirror)
        options = dict(OPTIONS, family=f"public-raid-{seed}")
        _CACHE[key] = blobs, [rl.export(b, **options) for b in blobs]
    return _CACHE[key]


def referees(**kwargs):
    return deepcopy([e["referee"] for e in group(**kwargs)[1]])


def yard():
    """A worker, a barracks and stock: enough to exercise every debit event."""
    config = {"schema": "sim.scenario.v1", "map": {"width": 32, "height": 20}, "seed": 5,
              "limit_s": 60, "slots": [{"id": 1, "age": 2, "stock": [130, 200, 45, 0]},
                                       {"id": 2}],
              "units": [{"label": "b", "owner": 1, "kind": "barracks", "pos": [8.5, 10.5]},
                        {"label": "h", "owner": 1, "kind": "house", "pos": [4, 10]},
                        {"label": "v", "owner": 1, "kind": "villager", "pos": [12, 10]},
                        {"label": "e", "owner": 2, "kind": "villager", "pos": [28, 10]}]}
    game = Session.scenario(config, manual=(1, 2))
    ids = {u.kind: u.id for u in game.observe(1).own}
    return game, ids["barracks"], ids["villager"]


REVIEW = dict(family="public-review-73", origins=rl.scene_origins())


def evidence_yard(cleanup="remove", producers=1, *, custom=False):
    """Independently extend the public yard to genuine, decided short endings."""
    original, _, _ = yard()
    config = deepcopy(original._spec["config"])
    config.update(seed=73, victory="conquest",
                  systems={"construction": {}, "endgame": {
                      "resign": {"allowed": True, "mode": cleanup}}})
    config["slots"][0]["stock"] = [300, 200, 100, 0]
    if producers == 2:
        config["units"].append(dict(label="b2", owner=1, kind="barracks", pos=[8.5, 5.5]))
    if custom:
        def factory(config, *, seed, rules, reverse):
            return scenario.reset(config, seed=seed, rules=rules, trace=True), {}
        factories = {"public-yard-factory": factory}
        game = Session.create("public-yard-factory", config, manual=(1, 2),
                              interval=1, factories=factories)
    else:
        factories = None
        game = Session.scenario(config, manual=(1, 2), interval=1)
    trains = [Order(u.id, "train", item="militia") for u in game.observe(1).own
              if u.kind == "barracks"]
    worker = next(u.id for u in game.observe(1).own if u.kind == "villager")
    return game, trains, Order(worker, "build", point=(14, 12), item="house"), factories


def decided_arm(parent, orders, loser=2):
    """Only the intervention differs until the next recorded external decision."""
    game = parent.fork()
    game.step({1: orders, 2: []})
    observed = game.observe(2)
    leave = Order(game.observe(loser).own[0].id, "resign")
    game.step({k: [leave] if k == loser else [] for k in game.seats})
    return game, observed


class EvidenceTests(unittest.TestCase):
    def test_documents_separate_inputs_from_referee_facts(self):
        blobs, exports = group()
        evidence = exports[0]
        self.assertEqual(set(evidence["inputs"]), {"1", "2"})
        for seat, doc in evidence["inputs"].items():
            self.assertEqual(set(doc), {"schema", "match", "root", "family", "seed", "seat", "hz",
                                        "rows"})
            for row in doc["rows"]:
                self.assertEqual(set(row), {"decision", "seat", "tick", "view"})
                self.assertEqual((row["view"]["owner"], row["view"]["tick"]),
                                 (int(seat), row["tick"]))
        # The seat view, not the referee's knowledge: the other side's stock is nowhere in it.
        self.assertNotIn("terminal", json.dumps(evidence["inputs"]))
        archive = Session.loads(blobs[0])
        self.assertEqual(evidence["referee"]["match"], archive.checksum)
        for i, turn in enumerate(evidence["referee"]["turns"][1:]):
            for seat, row in turn["seats"].items():
                self.assertEqual(row["view_sha256"],
                                 archive._log[i]["checkpoint"]["observations"][seat])

    def test_a_finished_burst_match_stays_referee_evidence_in_every_seat(self):
        burst = {"bursts": {"schema": "sim.bursts.v1", "weapons": {"knight": {
            "source": "synthetic test", "interrupt": "commit",
            "segments": [{"at": 0, "shots": 1, "attack": 6}, {"at": .3, "shots": 2, "attack": 4},
                         {"at": .75, "shots": 1, "attack": 12}]}}}, "endgame": {}}
        config = {"schema": "sim.scenario.v1", "map": {"width": 32, "height": 20}, "seed": 5, "hz": 10,
                  "limit_s": 60, "victory": "last_standing", "systems": burst,
                  "slots": [{"id": 1, "team": 1, "age": 3}, {"id": 2, "team": 1}, {"id": 3, "team": 2}],
                  "units": [{"label": "k", "owner": 1, "kind": "knight", "pos": [10, 8]},
                            {"label": "w", "owner": 2, "kind": "villager", "pos": [6, 8]},
                            {"label": "e", "owner": 3, "kind": "villager", "pos": [10.9, 8], "hp": 7}],
                  "orders": [{"owner": 1, "actor": "k", "verb": "attack", "target": "e"}]}
        game = Session.scenario(config, manual=(1, 2, 3), interval=1)
        while not game.done:
            game.step({k: [] for k in game.required})
        ends = [e for e in game.referee_events() if e["event"] == "burst_end"]
        self.assertEqual([(e["reason"], e["cancelled"]) for e in ends], [("target_gone", 1)])
        self.assertEqual(game._world.systems.bursts.state(), {"active": []})
        blob = game.dumps()
        self.assertEqual(Session.loads(blob).dumps(), blob)
        declared = rl.scene_origins()
        options = dict(family="public-burst-35", origins={k: declared[min(declared)] for k in ("1", "2", "3")})
        evidence = rl.export(blob, **options)
        rl.verify(evidence, blob, **options)
        self.assertEqual(set(evidence["inputs"]), {"1", "2", "3"})
        self.assertIs(evidence["referee"]["training_eligible"], False)
        self.assertEqual(evidence["referee"]["terminal"]["winners"], [1, 2])
        for doc in evidence["inputs"].values():
            for row in doc["rows"]:
                # The public list of enabled modules is the only place that names bursts.
                view = dict(row["view"], modules=[])
                self.assertNotIn("burst", json.dumps(view))

    def test_no_label_split_or_permission_is_issued(self):
        referee = group()[1][0]["referee"]
        self.assertIs(referee["training_eligible"], False)
        self.assertIsNone(referee["legal_menu"])
        text = json.dumps(group()[1][0])
        for word in ("split", "label", "reward", "score"):
            self.assertNotIn(f'"{word}"', text.replace('"label": "research-1', ""))

    def test_debit_is_tied_to_the_order_and_followed_to_completion(self):
        militia, _, hold = referees()
        row = militia["turns"][1]["seats"]["1"]
        self.assertEqual(row["orders"][0]["item"], "militia")
        payment = row["payments"][0]
        self.assertEqual((payment["status"], payment["tick"], payment["cost"]),
                         ("paid", 4, [60, 0, 20, 0]))
        self.assertGreater(payment["completed"], 4)
        self.assertEqual(hold["turns"][1]["seats"]["1"]["payments"], [])

    def test_held_turns_are_not_demonstrations(self):
        referee = referees()[0]
        self.assertEqual(referee["turns"][1]["seats"]["1"]["refusals"], [])
        self.assertEqual(referee["turns"][2]["seats"]["1"]["refusals"], ["no_decision"])
        self.assertEqual(referee["audit"]["1"]["policy"]["without_refusal"], 2)

    def test_every_document_edit_is_found_by_replay(self):
        blobs, exports = group()

        def view(e):
            return e["inputs"]["1"]["rows"][1]["view"]

        def paid(e):
            return e["referee"]["turns"][1]["seats"]["1"]["payments"]

        cases = {
            "hidden field": lambda e: view(e).update(opponent_stock=[1, 2, 3, 4]),
            "nested hidden field": lambda e: view(e)["own"][0].update(enemy_order="attack"),
            "other seat's view": lambda e: e["inputs"]["1"]["rows"][1].update(
                view=e["inputs"]["2"]["rows"][1]["view"]),
            "payment removed": lambda e: paid(e).clear(),
            "payment repeated": lambda e: paid(e).append(deepcopy(paid(e)[0])),
            "cheaper payment": lambda e: paid(e)[0]["cost"].__setitem__(0, 1),
            "changed winner": lambda e: e["referee"]["terminal"].update(winners=[1]),
            "eligible": lambda e: e["referee"].update(training_eligible=True),
            "new family": lambda e: e["referee"].update(family="another"),
            "refusal dropped": lambda e: e["referee"]["turns"][2]["seats"]["1"].update(refusals=[]),
        }
        self.assertEqual(rl.verify(exports[0], blobs[0], **OPTIONS), [])
        for name, change in cases.items():
            with self.subTest(name):
                evidence = deepcopy(exports[0])
                change(evidence)
                self.assertTrue(list(rl._differences(evidence, exports[0])))
        self.assertTrue(rl.verify(evidence, blobs[0], **OPTIONS))

    def test_damaged_or_divergent_archive_is_rejected(self):
        blob = group()[0][0]
        with self.assertRaises(ReplayError):
            rl.export(blob.replace(b'"militia"', b'"spearman"', 1), **OPTIONS)
        # A recomputed digest does not help: the world has to replay to the same state.
        body = json.loads(blob)
        body["payload"]["frames"][1]["orders"]["1"] = []
        body["sha256"] = rl.digest(body["payload"])
        with self.assertRaises(ReplayError):
            rl.export(rl.encode(body), **OPTIONS)


class RefusalTests(unittest.TestCase):
    def audit(self, game, **options):
        referee = rl.export(game.dumps(), **{**OPTIONS, **options})["referee"]
        return referee, referee["turns"][-1]["seats"]["1"], referee["audit"]["1"]

    def test_undecided_endings_never_reach_value_or_q(self):
        timeout = referees(foes=("ram",), seed=31)[0]
        self.assertEqual(timeout["terminal"]["decided"], False)
        self.assertEqual(timeout["audit"]["1"]["value"], ["terminal_timeout"])
        self.assertIn("terminal_timeout", timeout["audit"]["1"]["q"])
        self.assertEqual(timeout["turns"][1]["seats"]["1"]["refusals"], [])
        game, barracks, _ = yard()
        game.step({1: [Order(barracks, "train", item="militia")], 2: []})
        referee, row, audit = self.audit(game)
        self.assertEqual(audit["value"], ["terminal_truncated"])
        self.assertEqual(row["refusals"], [])

    def test_rejected_orders_are_never_charged(self):
        game, barracks, _ = yard()
        order = Order(barracks, "train", item="militia")
        for orders, reason in (([order, order], "conflict"),
                               ([Order(barracks, "train", item="knight")], "locked")):
            with self.subTest(reason):
                trial = game.fork(manual=(1, 2))
                trial.step({1: orders, 2: []})
                _, row, _ = self.audit(trial)
                self.assertEqual({r["reason"] for r in row["receipts"]}, {reason})
                self.assertEqual({p["status"] for p in row["payments"]}, {"not_charged"})
                self.assertEqual(row["refusals"], ["order_rejected"])

    def test_refund_build_and_two_debits_in_one_turn(self):
        game, barracks, worker = yard()
        game.step({1: [Order(barracks, "train", item="militia"),
                       Order(worker, "build", point=(14, 12), item="house")], 2: []})
        game.step({1: [Order(barracks, "cancel")], 2: []})
        referee, row, _ = self.audit(game)
        train, build = referee["turns"][0]["seats"]["1"]["payments"]
        self.assertEqual((train["event"], train["refund"]),
                         ("queued", {"tick": 4, "amount": [60, 0, 20, 0]}))
        self.assertEqual((build["event"], build["cost"], build["refund"]),
                         ("foundation", [0, 25, 0, 0], None))
        self.assertEqual(row["payments"], [{"status": "free"}])

    def test_resignation_removes_unfinished_paid_site_as_a_loss(self):
        for cleanup, event in (("remove", "removed"), ("kill", "death")):
            with self.subTest(cleanup=cleanup):
                parent, _, site, _ = evidence_yard(cleanup)
                game, _ = decided_arm(parent, [site], loser=1)
                blob = game.dumps()
                evidence = rl.export(blob, **REVIEW)
                self.assertEqual(rl.verify(evidence, blob, **REVIEW), [])
                self.assertEqual(evidence["referee"]["terminal"]["reason"], "resign")
                paid = evidence["referee"]["turns"][0]["seats"]["1"]["payments"][0]
                foundation = next(e for e in game.referee_events() if e["event"] == "foundation")
                loss = next(e for e in game.referee_events() if e["event"] == event
                            and e["actor"] == foundation["actor"])
                self.assertEqual((paid["cost"], paid["refund"], paid["completed"], paid["lost"]),
                                 ([0, 25, 0, 0], None, None, loss["tick"]))
                self.assertTrue(evidence["referee"]["reconciliation"]["ok"])

    def test_verb_with_unmodelled_price_stays_unknown(self):
        for verb, status in (("repair", "unknown"), ("sell", "unknown"), ("move", "free")):
            order = dict(actor=7, verb=verb, target=0, point=None, item="")
            event = dict(tick=4, event="accepted", actor=7, owner=1, verb=verb, item="")
            self.assertEqual(rl._payments([event], [(4, {1: [order]})])[0][1], [{"status": status}])

    def test_debit_attribution_fails_closed(self):
        orders = [dict(actor=7, verb="train", target=0, point=None, item="militia")]
        debit = dict(tick=4, event="queued", actor=7, item="militia", cost=(60, 0, 20, 0))
        accepted = dict(tick=4, event="accepted", actor=7, owner=1, verb="train", item="militia")

        def status(*events):
            return rl._payments(events, [(4, {1: orders})])[0][1][0]["status"]

        self.assertEqual(status(debit, accepted), "paid")
        for name, events in {
                "no debit": (accepted,), "two debits": (debit, debit, accepted),
                "late debit": (accepted, debit), "no receipt": (debit,),
                "other producer": (dict(debit, actor=8), accepted),
                "other item": (dict(debit, item="spearman"), accepted),
                "other kind": (dict(debit, event="foundation", builder=7), accepted),
                "charged rejection": (debit, dict(accepted, event="rejected"))}.items():
            with self.subTest(name):
                self.assertEqual(status(*events), "unknown")

    def test_failed_reconciliation_refuses_every_use(self):
        game, _, _ = yard()
        game.step({1: [], 2: []})
        broken = dict(reconciliation=dict(ok=False, checks={"economy": "error"}))
        with patch.object(rl.accounting, "summarize", return_value=broken):
            _, row, audit = self.audit(game)
        self.assertEqual(row["refusals"], ["accounting_mismatch"])
        self.assertIn("accounting_mismatch", audit["value"])

    def test_undeclared_or_tainted_sources(self):
        blob, row = group()[0][0], rl.scene_origins()["1"]
        cases = (({}, "origin_unknown"),
                 (dict(row, input="referee"), "hidden_information"),
                 (dict(row, assists=["manager"]), "assisted_dispatch"),
                 (dict(row, approximations=["market"]), "simulation_approximate"),
                 (dict(row, diagnostic=True), "script_diagnostic"))
        for change, code in cases:
            with self.subTest(code):
                origins = {"1": row, "2": change} if change else {"1": row}
                referee = rl.export(blob, family="f", origins=origins)["referee"]
                self.assertEqual(referee["turns"][1]["seats"]["2"]["refusals"], [code])
                self.assertEqual(referee["turns"][1]["seats"]["1"]["refusals"], [])
                # One tainted seat taints the ending for both.
                self.assertEqual([a["value"] for a in referee["audit"].values()], [[code]] * 2)
        with self.assertRaises(ReplayError):
            rl.export(blob, origins={"1": dict(row, controller="me")})
        self.assertEqual(rl.export(blob, origins=rl.scene_origins())["referee"]["audit"]["1"]
                         ["value"], ["family_missing"])

    def test_script_match_is_diagnostic_and_reports_approximation(self):
        from sim.per.host_match import Package, ScriptMatch
        from sim.per.sources import MappingSource
        source = b"(defrule (true) => (train villager) (disable-self))"
        match = ScriptMatch(Match(), {1: Package(MappingSource({"a.per": source}), "a.per")},
                            idle=(2,))
        match.run(4)
        blob, origins = rl.script_evidence(match)
        self.assertEqual(set(origins), {"1", "2"})
        referee = rl.export(blob, family="script", origins=origins)["referee"]
        self.assertIn("script_diagnostic", referee["audit"]["1"]["value"])
        self.assertIn("script_diagnostic", referee["turns"][0]["seats"]["1"]["refusals"])
        self.assertEqual(origins["1"]["approximations"], sorted(match.approximation_counts(1)))
        self.assertIs(match.report()["training_eligible"], False)


class ForkTests(unittest.TestCase):
    def refused(self, code, rows):
        result = rl.compare_forks(rows)
        self.assertIn(code, result["refusals"])
        self.assertIs(result["training_eligible"], False)

    def test_decided_siblings_with_an_unpaid_control(self):
        for mirror, seat in ((False, 1), (True, 2)):
            result = rl.compare_forks(referees(mirror=mirror))
            self.assertEqual((result["refusals"], result["seat"], result["tick"]), ([], seat, 4))
            self.assertEqual([[p["cost"] for p in b["payments"]] for b in result["branches"]],
                             [[[60, 0, 20, 0]], [[35, 25, 0, 0]], []])

    def test_one_undecided_branch_refuses_the_whole_group(self):
        rows = referees(foes=("ram",), seed=31)
        self.assertEqual([r["terminal"]["status"] for r in rows], ["timeout", "timeout", "win"])
        self.assertEqual(rl.compare_forks(rows)["refusals"], ["fork_undecided"])

    def test_missing_repeated_and_unrelated_branches(self):
        rows = referees()
        self.refused("fork_missing", rows[:1])
        self.refused("fork_missing", [])
        self.refused("match_duplicate", [rows[0], rows[0]])
        self.refused("fork_incomparable", [rows[0], referees(mirror=True)[1]])

    def test_changed_conditions(self):
        for name in ("engine", "rules", "origins", "family", "seed"):
            with self.subTest(name):
                rows = referees()
                rows[1][name] = None
                self.refused("fork_incomparable", rows)

    def test_same_execution_is_not_a_contrast(self):
        parent, _, worker = yard()
        rows = []
        for orders in ([], [Order(worker, "move", point=(14, 10))]):
            branch = parent.fork(manual=(1, 2))
            branch.step({1: orders, 2: []})
            rows.append(rl.export(branch.dumps(), **OPTIONS)["referee"])
        self.assertEqual(rl.compare_forks(rows)["refusals"],
                         ["fork_no_executed_difference", "fork_undecided"])

    def test_same_action_twice_in_a_group(self):
        parent, barracks, _ = yard()
        rows = []
        for item, turns in (("militia", 1), ("militia", 2), (None, 1)):
            branch = parent.fork(manual=(1, 2))
            branch.step({1: [Order(barracks, "train", item=item)] if item else [], 2: []})
            branch.control()
            for _ in range(turns):
                branch.step(ticks=turns)
            rows.append(rl.export(branch.dumps(), **OPTIONS)["referee"])
        self.refused("fork_duplicate_action", rows)

    def test_refund_rejection_and_unknown_payment(self):
        for code, change in (
                ("payment_refunded", lambda r: r["payments"][0].update(refund={"tick": 8})),
                ("payment_unknown", lambda r: r["payments"][0].update(status="unknown")),
                ("order_rejected", lambda r: r["receipts"][0].update(accepted=False))):
            with self.subTest(code):
                rows = referees()
                change(rows[0]["turns"][1]["seats"]["1"])
                self.refused(code, rows)

    def test_two_seats_or_a_different_continuation(self):
        parent, barracks, worker = yard()
        blobs = []
        for mine, other, keep in (("militia", [], ()), (None, [], (1,))):
            branch = parent.fork(manual=(1, 2))
            branch.step({1: [Order(barracks, "train", item=mine)] if mine else [], 2: other})
            branch.control(manual=keep)
            branch.step({k: [] for k in keep})
            blobs.append(branch.dumps())
        foe = parent.fork(manual=(1, 2))
        foe.step({1: [Order(barracks, "train", item="militia")],
                  2: [Order(foe.observe(2).own[0].id, "move", point=(20, 10))]})
        foe.control()
        foe.step()
        base, continued, both = (rl.export(b, **OPTIONS)["referee"]
                                 for b in (*blobs, foe.dumps()))
        self.refused("fork_incomparable", [base, continued])  # seat 1 stays external in one arm
        self.refused("fork_incomparable", [continued, both])  # two seats changed at once

    def test_families_keep_seats_mirrors_and_descendants_together(self):
        rows = referees() + referees(mirror=True)
        self.assertEqual({c for r in rl.audit_set(rows) for c in r["refusals"]}, set())
        self.assertEqual({r["family"] for r in rows}, {"public-raid-29"})
        for change, code in ((lambda r: r.update(family="other"), "opening_crosses_families"),
                             (lambda r: r.update(seed=30), "family_mixes_seeds"),
                             (lambda r: r.update(engine="x"), "engine_mixed"),
                             (lambda r: r["rules"].update(fingerprint="x"), "rules_mixed"),
                             (lambda r: r.update(match=rows[1]["match"]), "match_duplicate"),
                             (lambda r: r.update(family=None), "family_missing")):
            with self.subTest(code):
                changed = deepcopy(rows)
                change(changed[0])
                self.assertIn(code, rl.audit_set(changed)[0]["refusals"])

    def replayed(self, game, options=REVIEW):
        self.assertTrue(game.done)
        blob = game.dumps()
        evidence = rl.export(blob, **options)
        self.assertEqual(rl.verify(evidence, blob, **options), [])
        self.assertIs(evidence["referee"]["training_eligible"], False)
        return evidence["referee"]

    def test_same_actual_paid_multiset_in_another_order_is_not_a_contrast(self):
        parent, trains, site, _ = evidence_yard()
        a, _ = decided_arm(parent, [trains[0], site])
        b, _ = decided_arm(parent, [site, trains[0]])
        rows = [self.replayed(g) for g in (a, b)]
        self.assertTrue(all(a.observe(k) == b.observe(k) for k in a.seats))
        self.assertEqual(a._world.checksum(), b._world.checksum())
        self.assertNotEqual(rows[0]["final_state"], rows[1]["final_state"])
        self.assertNotEqual(rows[0]["played_history"], rows[1]["played_history"])
        self.assertEqual([r["refusals"] for r in rl.audit_set(rows)], [[], []])
        # The history is genuinely different (not a duplicate recording),
        # but the same debit multiset is not a useful spending comparison.
        fork = rl.compare_forks(rows)
        self.assertEqual(fork["refusals"], ["fork_no_executed_difference"])
        self.assertEqual([[p["cost"] for p in b["payments"]] for b in fork["branches"]],
                         [[[60, 0, 20, 0], [0, 25, 0, 0]],
                          [[0, 25, 0, 0], [60, 0, 20, 0]]])

    def test_real_debit_multiplicity_not_lost_and_every_pair_must_differ(self):
        parent, trains, _, _ = evidence_yard(producers=2)
        self.assertEqual(len(trains), 2)
        games = [decided_arm(parent, orders)[0] for orders in (trains[:1], trains, trains[::-1])]
        rows = [self.replayed(g) for g in games]
        distinct = rl.compare_forks(rows[:2])
        self.assertEqual(distinct["refusals"], [])
        self.assertEqual([[p["cost"] for p in b["payments"]] for b in distinct["branches"]],
                         [[[60, 0, 20, 0]], [[60, 0, 20, 0], [60, 0, 20, 0]]])
        self.refused("fork_no_executed_difference", rows)

    def test_different_later_manual_commands_cannot_explain_first_action(self):
        parent, trains, _, _ = evidence_yard()
        a, seen_a = decided_arm(parent, trains, loser=2)
        b, seen_b = decided_arm(parent, [], loser=1)
        self.assertEqual(seen_a, seen_b)
        rows = [self.replayed(g) for g in (a, b)]
        self.assertEqual([r["terminal"]["winners"] for r in rows], [[1], [2]])
        self.assertTrue(all(r["terminal"]["decided"] and not r["audit"]["1"]["value"]
                            for r in rows))
        self.assertEqual(rl.compare_forks(rows)["refusals"], ["fork_continuation_unverified"])
        # Exact subsequent open-loop commands, including a real resignation,
        # are comparable even though a differing external callback is not.
        held, _ = decided_arm(parent, [], loser=2)
        self.assertEqual(rl.compare_forks([rows[0], self.replayed(held)])["refusals"], [])

    def test_native_replayed_decisions_can_legitimately_differ(self):
        book = openings()
        book["systems"] = {"endgame": {"resign": {"allowed": True, "mode": "remove"}}}
        parent = Session.match(Match(limit_s=12, interval=1, spacing=25,
                                     stock=(250, 250, 150, 0), ages=(2, 2)),
                               seed=87, manual=(1, 2), book=book)
        tc = next(u.id for u in parent.observe(1).own if u.kind == "town_center")
        foe = next(u.id for u in parent.observe(2).own if u.kind == "town_center")
        rows = []
        for choice in ([Order(tc, "train", item="villager")], []):
            game = parent.fork()
            game.step({1: choice, 2: []})
            game.control()  # actual built-in governors, replayed by the engine
            game.step()
            game.step()
            # Fixed, identical external tape only at the end.
            game.control(manual=(2,))
            game.step({2: [Order(foe, "resign")]})
            rows.append(self.replayed(game, dict(REVIEW, family="public-native-87")))
        self.assertNotEqual(rows[0]["turns"][1]["seats"]["1"]["orders"],
                            rows[1]["turns"][1]["seats"]["1"]["orders"])
        self.assertEqual([r["terminal"]["winners"] for r in rows], [[1], [1]])
        self.assertEqual(rl.compare_forks(rows)["refusals"], [])

    def test_external_tape_missing_coverage_and_different_timing_are_refused(self):
        parent, trains, _, _ = evidence_yard()
        a, _ = decided_arm(parent, trains)
        b = parent.fork()
        b.step({1: [], 2: []})
        b.step({1: [], 2: []})  # an additional external choice before the same resignation
        foe = next(u.id for u in b.observe(2).own)
        b.step({1: [], 2: [Order(foe, "resign")]})
        self.refused("fork_continuation_unverified", [self.replayed(a), self.replayed(b)])

    def test_variable_cadence_after_a_sibling_ends_is_not_verified(self):
        blobs, evidence = group()
        rows = [e["referee"] for e in evidence]
        long, short = 1, 2  # both genuinely decided, one has more held steps
        count = len(rows[short]["turns"])
        self.assertGreater(len(rows[long]["turns"]), count)
        self.assertEqual(rl.compare_forks([rows[long], rows[short]])["refusals"], [])
        resumed = Session.loads(blobs[long], at=count)
        self.assertFalse(resumed.done)
        resumed.control()
        resumed.step(ticks=1)
        while not resumed.done:
            resumed.step()
        changed = self.replayed(resumed, OPTIONS)
        self.refused("fork_continuation_unverified", [changed, rows[short]])

    def test_custom_host_factory_identity_not_proven_by_single_replay(self):
        parent, trains, _, factories = evidence_yard(custom=True)
        rows = [self.replayed(decided_arm(parent, orders)[0], dict(REVIEW, factories=factories))
                for orders in (trains, [])]
        self.assertEqual(rl.compare_forks(rows)["refusals"],
                         ["fork_continuation_unverified", "recording_history_unverified"])
        self.assertTrue(all(r["played_history"] is None for r in rows))
        self.assertTrue(all(r["refusals"] == ["recording_history_unverified"]
                            for r in rl.audit_set(rows)))

    def test_saved_terminal_assignment_cannot_count_the_same_history_twice(self):
        parent, trains, _, _ = evidence_yard()
        game, _ = decided_arm(parent, trains)
        again = game.fork()
        again.control()  # changes only the next control assignment, not played frames
        a, b = [self.replayed(g) for g in (game, again)]
        self.assertNotEqual(a["match"], b["match"])
        self.assertEqual((a["root"], a["turns"], a["final_state"]),
                         (b["root"], b["turns"], b["final_state"]))
        self.assertEqual(a["played_history"], b["played_history"])
        self.assertEqual([r["refusals"] for r in rl.audit_set([a, b])],
                         [["match_duplicate"], ["match_duplicate"]])
        self.refused("match_duplicate", [a, b])

    def test_terminal_requested_but_unexecuted_ticks_cannot_count_again(self):
        parent, trains, _, _ = evidence_yard()
        games = []
        for requested in (1, 5):
            game = parent.fork()
            game.step({1: trains, 2: []})
            foe = game.observe(2).own[0].id
            game.step({1: [], 2: [Order(foe, "resign")]}, ticks=requested)
            games.append(game)
        a, b = games
        self.assertEqual((a.tick, b.tick), (5, 5))
        self.assertEqual(a._log[:-1], b._log[:-1])
        self.assertEqual({k: v for k, v in a._log[-1].items() if k != "ticks"},
                         {k: v for k, v in b._log[-1].items() if k != "ticks"})
        self.assertEqual(a._world.checksum(), b._world.checksum())
        self.assertTrue(all(a.observe(k) == b.observe(k) for k in a.seats))
        x, y = [self.replayed(g) for g in games]
        self.assertEqual((x["turns"][-1]["ticks"], y["turns"][-1]["ticks"]), (1, 5))
        self.assertNotEqual(x["match"], y["match"])
        self.assertNotEqual(x["final_state"], y["final_state"])
        self.assertEqual(x["played_history"], y["played_history"])
        self.assertEqual(x["terminal"], y["terminal"])
        self.assertEqual([r["refusals"] for r in rl.audit_set([x, y])],
                         [["match_duplicate"], ["match_duplicate"]])
        self.refused("match_duplicate", [x, y])

    def test_first_frame_terminal_and_clock_terminal_normalization(self):
        parent, _, _, _ = evidence_yard()
        # A terminal in the very first executed tick has no earlier command
        # frames, but its actual orders, receipts and checkpoint still bind
        # the identity.
        early = []
        for requested in (1, 8):
            g = parent.fork()
            foe = g.observe(2).own[0].id
            g.step({1: [], 2: [Order(foe, "resign")]}, ticks=requested)
            self.assertEqual(g.tick, 1)
            early.append(self.replayed(g))
        self.assertEqual(early[0]["played_history"], early[1]["played_history"])
        self.assertNotEqual(early[0]["match"], early[1]["match"])
        self.assertEqual([r["refusals"] for r in rl.audit_set(early)],
                         [["match_duplicate"], ["match_duplicate"]])
        # Even timeout (not a decided result) is an actual terminal; a
        # requested duration greater than its clock has no extra history.
        config = deepcopy(parent._spec["config"])
        config["limit_s"] = 1
        clock = Session.scenario(config, manual=(1, 2), interval=1)
        rows = []
        for requested in (4, 12):
            g = clock.fork()
            g.step({1: [], 2: []}, ticks=requested)
            self.assertTrue(g.done)
            self.assertEqual(g.tick, 4)
            rows.append(self.replayed(g))
        self.assertEqual([r["terminal"]["status"] for r in rows], ["timeout", "timeout"])
        self.assertTrue(all(not r["terminal"]["decided"] for r in rows))
        self.assertEqual(rows[0]["played_history"], rows[1]["played_history"])
        self.refused("match_duplicate", rows)

    def test_actual_nonterminal_durations_remain_distinct(self):
        parent, trains, _, _ = evidence_yard()
        rows = []
        for duration in (1, 5):
            g = parent.fork()
            g.step({1: trains, 2: []}, ticks=duration)
            self.assertFalse(g.done)
            self.assertEqual(g.tick, duration)
            blob = g.dumps()
            evidence = rl.export(blob, **REVIEW)
            self.assertEqual(rl.verify(evidence, blob, **REVIEW), [])
            rows.append(evidence["referee"])
        self.assertNotEqual(rows[0]["final_state"], rows[1]["final_state"])
        self.assertNotEqual(rows[0]["played_history"], rows[1]["played_history"])
        self.assertEqual([r["refusals"] for r in rl.audit_set(rows)], [[], []])

    def test_unused_scheduler_defaults_are_not_independent_played_recordings(self):
        parent, trains, _, _ = evidence_yard()
        config = parent._spec["config"]
        book = openings()
        book["systems"] = {"endgame": {"resign": {"allowed": True, "mode": "remove"}}}

        def match(config_interval, session_interval):
            return Session.match(Match(limit_s=15, interval=config_interval),
                                 seed=17, manual=(1, 2), interval=session_interval, book=book)

        def arena(config_interval, session_interval):
            return Session.arena(Arena(Army({"militia": 1}), Army({"militia": 1}),
                                       interval=config_interval, limit_s=15, systems=book["systems"]),
                                 seed=17, manual=(1, 2), interval=session_interval)

        for mode, games in (
                ("scenario", [Session.scenario(config, manual=(1, 2), interval=i)
                              for i in (1, 2)]),
                ("match", [match(a, b) for a, b in ((1, 1), (1, 2), (2, 1), (2, 2))]),
                ("arena", [arena(a, b) for a, b in ((1, 1), (1, 2), (2, 1), (2, 2))])):
            with self.subTest(mode=mode):
                for game in games:
                    own = ([Order(next(u.id for u in game.observe(1).own
                                       if u.kind == "town_center"), "train", item="villager")]
                           if mode == "match" else trains if mode == "scenario" else [])
                    game.step({1: own, 2: []}, ticks=game.hz)
                    foe = game.observe(2).own[0].id
                    game.step({1: [], 2: [Order(foe, "resign")]}, ticks=5)
                    self.assertEqual(game.tick, game.hz + 1)
                    self.assertEqual(game._initial, games[0]._initial)
                    self.assertEqual(game._log, games[0]._log)
                    self.assertEqual(game.referee_events(), games[0].referee_events())
                    self.assertEqual(game._world.checksum(), games[0]._world.checksum())
                    self.assertTrue(all(game.observe(k) == games[0].observe(k) for k in game.seats))
                rows = [self.replayed(game) for game in games]
                for field in ("match", "root", "final_state"):
                    self.assertEqual(len({r[field] for r in rows}), len(games))
                self.assertEqual(len({r["played_history"] for r in rows}), 1)
                self.assertEqual([r["refusals"] for r in rl.audit_set(rows)],
                                 [["match_duplicate"]] * len(rows))
                self.refused("match_duplicate", rows)
                # The normalized identity NEVER supplies fork ancestry.
                self.refused("fork_incomparable", rows)

    def test_actual_default_cadence_and_joint_control_remain_distinct(self):
        parent, trains, _, _ = evidence_yard()
        config = parent._spec["config"]
        games = []
        for mode in ("default-one", "explicit-one", "default-two", "held-seat"):
            game = Session.scenario(config, manual=(1, 2),
                                    interval=2 if mode in ("explicit-one", "default-two") else 1)
            if mode == "held-seat":
                game.control(manual=(1,))
                game.step({1: trains})
                game.control(manual=(1, 2))
            else:
                game.step({1: trains, 2: []}, ticks=game.hz if mode == "explicit-one" else None)
            game.step({1: [], 2: [Order(game.observe(2).own[0].id, "resign")]}, ticks=5)
            games.append(game)
        self.assertEqual([g.tick for g in games], [5, 5, 9, 5])
        self.assertEqual(games[0]._log, games[1]._log)
        # A held seat versus an active external seat's empty batch can end
        # at exactly the same world but describes a different joint recording.
        self.assertEqual(games[0]._world.checksum(), games[3]._world.checksum())
        rows = [self.replayed(g) for g in games]
        self.assertEqual(rows[0]["played_history"], rows[1]["played_history"])
        self.assertEqual(len({rows[i]["played_history"] for i in (0, 2, 3)}), 3)
        self.assertEqual([r["refusals"] for r in rl.audit_set(rows)],
                         [["match_duplicate"], ["match_duplicate"], [], []])

    def test_match_default_step_and_replayed_native_controller(self):
        book = openings()
        book["systems"] = {"endgame": {"resign": {"allowed": True, "mode": "remove"}}}
        games = []
        for explicit, interval in ((True, 1), (True, 2), (False, 2)):
            # Leave seat 1 to the actual native governor. With no session
            # override Match.interval really is the default step length.
            game = Session.match(Match(limit_s=15, interval=interval), seed=17,
                                 manual=(2,), book=book)
            game.step({2: []}, ticks=2 if explicit else None)
            game.step({2: [Order(game.observe(2).own[0].id, "resign")]}, ticks=5)
            games.append(game)
            self.assertTrue(game._log[0]["orders"]["1"])
        self.assertEqual(games[0]._log, games[1]._log)
        self.assertEqual([g.tick for g in games], [3, 3, 5])
        rows = [self.replayed(game) for game in games]
        self.assertEqual(rows[0]["played_history"], rows[1]["played_history"])
        self.assertNotEqual(rows[0]["played_history"], rows[2]["played_history"])
        self.assertEqual([r["refusals"] for r in rl.audit_set(rows)],
                         [["match_duplicate"], ["match_duplicate"], []])

    def test_normalized_history_binds_real_opening_and_native_policy(self):
        parent, trains, _, _ = evidence_yard()
        config = parent._spec["config"]
        other_config = deepcopy(config)
        other_config["slots"][0]["stock"][1] += 10
        other_rules = Rules.load().export()
        other_rules["types"]["militia"]["hp"] += 1
        scenarios = [Session.scenario(layout, manual=(1, 2), interval=interval,
                                      seed=seed, rules=rules)
                     for layout, interval, seed, rules in (
                         (config, 1, 73, None), (other_config, 2, 73, None),
                         (config, 2, 73, other_rules), (config, 2, 74, None))]
        rows = []
        for game in scenarios:
            game.step({1: trains, 2: []}, ticks=4)
            game.step({1: [], 2: [Order(game.observe(2).own[0].id, "resign")]}, ticks=5)
            rows.append(self.replayed(game, dict(REVIEW, family=f"yard-{game._world.seed}")))
        self.assertEqual(len({r["played_history"] for r in rows}), len(rows))
        self.assertTrue(all("match_duplicate" not in r["refusals"] for r in rl.audit_set(rows)))
        self.assertTrue(all("rules_mixed" in r["refusals"] for r in rl.audit_set(rows)))
        # Different built-in controller plans are genuine opening settings,
        # even when both happen to be taken over for the entire recording.
        book = openings()
        book["systems"] = {"endgame": {"resign": {"allowed": True, "mode": "remove"}}}
        games = []
        for plans, reverse in ((("balanced", "balanced"), False),
                               (("rush", "balanced"), False),
                               (("balanced", "balanced"), True)):
            game = Session.match(Match(limit_s=15, strategies=plans), seed=17,
                                 manual=(1, 2), reverse=reverse, interval=2, book=book)
            game.step({1: [], 2: []}, ticks=2)
            game.step({1: [], 2: [Order(game.observe(2).own[0].id, "resign")]}, ticks=5)
            games.append(game)
        self.assertEqual(games[0]._initial, games[1]._initial)
        self.assertEqual(games[0]._log, games[1]._log)
        self.assertNotEqual(games[0]._initial, games[2]._initial)
        rows = [self.replayed(game) for game in games]
        self.assertEqual(len({r["played_history"] for r in rows}), 3)
        self.assertEqual([r["refusals"] for r in rl.audit_set(rows)], [[], [], []])

    def test_legacy_or_altered_played_history_requires_reverification(self):
        parent, trains, _, _ = evidence_yard()
        game, _ = decided_arm(parent, trains)
        blob = game.dumps()
        evidence = rl.export(blob, **REVIEW)
        old = deepcopy(evidence)
        old["referee"].pop("played_history")
        self.assertEqual(rl.verify(old, blob, **REVIEW), [".referee.played_history"])
        self.assertEqual(rl.audit_set([old["referee"]])[0]["refusals"],
                         ["recording_history_unverified"])
        self.refused("recording_history_unverified", [old["referee"], evidence["referee"]])
        changed = deepcopy(evidence)
        changed["referee"]["played_history"] = "0" * 64
        self.assertEqual(rl.verify(changed, blob, **REVIEW), [".referee.played_history"])
        # R2 had a hash, but no versioned opening normalization. An old hash
        # cannot silently pass the new multi-recording audit.
        for version in (None, 1, True, "2"):
            legacy = deepcopy(evidence)
            if version is None:
                legacy["referee"].pop("played_history_version")
            else:
                legacy["referee"]["played_history_version"] = version
            self.assertEqual(rl.verify(legacy, blob, **REVIEW),
                             [".referee.played_history_version"])
            self.assertEqual(rl.audit_set([legacy["referee"]])[0]["refusals"],
                             ["recording_history_unverified"])
            self.refused("recording_history_unverified", [legacy["referee"], evidence["referee"]])

    def test_two_unpaid_siblings_do_not_pass_beside_a_paid_branch(self):
        parent, trains, _, _ = evidence_yard()
        worker = next(u.id for u in parent.observe(1).own if u.kind == "villager")
        rows = [self.replayed(decided_arm(parent, orders)[0]) for orders in (
            trains, [Order(worker, "move", point=(15, 10))], [])]
        self.assertEqual(rl.compare_forks(rows)["refusals"], ["fork_no_executed_difference"])
        self.assertEqual(rl.compare_forks(rows[:2])["refusals"], [])
        self.assertEqual(rl.compare_forks(rows[1:])["refusals"], ["fork_no_executed_difference"])


class CommandTests(unittest.TestCase):
    def run_main(self, *args):
        out = StringIO()
        with redirect_stdout(out):
            code = rl.main([str(a) for a in args])
        return code, json.loads(out.getvalue())

    def test_cli_duplicate_played_history_after_unexecuted_terminal_ticks(self):
        parent, trains, _, _ = evidence_yard()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            origins = root / "origins.json"
            origins.write_text(json.dumps(REVIEW["origins"]))
            dirs = []
            for i, (requested, interval) in enumerate(((1, 1), (5, 1), (5, 2))):
                g = Session.scenario(parent._spec["config"], manual=(1, 2), interval=interval)
                g.step({1: trains, 2: []}, ticks=4)
                foe = g.observe(2).own[0].id
                g.step({1: [], 2: [Order(foe, "resign")]}, ticks=requested)
                archive, directory = root / f"{i}.json", root / f"evidence-{i}"
                archive.write_bytes(g.dumps())
                args = ("--archive", archive, "--family", REVIEW["family"], "--origins", origins)
                self.assertEqual(self.run_main("export", *args, "--output", directory)[0], 0)
                self.assertEqual(self.run_main("verify", *args, "--evidence", directory),
                                 (0, {"status": "MATCH", "differences": [], "count": 0}))
                dirs.append(directory)
            code, result = self.run_main("fork", *dirs)
            self.assertEqual(code, 3)
            self.assertIn("match_duplicate", result["refusals"])
            self.assertEqual([r["refusals"] for r in result["links"]],
                             [["match_duplicate"]] * 3)

    def test_cli_independent_verify_match_but_fork_refused_for_equal_debits_and_confounds(self):
        parent, trains, site, _ = evidence_yard()
        cases = [
            ([decided_arm(parent, [trains[0], site])[0],
              decided_arm(parent, [site, trains[0]])[0]], "fork_no_executed_difference"),
            ([decided_arm(parent, trains, loser=2)[0],
              decided_arm(parent, [], loser=1)[0]], "fork_continuation_unverified")]
        for games, reason in cases:
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                origins = root / "origins.json"
                origins.write_text(json.dumps(REVIEW["origins"]))
                dirs = []
                for i, game in enumerate(games):
                    archive, directory = root / f"{i}.json", root / f"evidence-{i}"
                    archive.write_bytes(game.dumps())
                    args = ("--archive", archive, "--family", REVIEW["family"], "--origins", origins)
                    self.assertEqual(self.run_main("export", *args, "--output", directory)[0], 0)
                    self.assertEqual(self.run_main("verify", *args, "--evidence", directory),
                                     (0, {"status": "MATCH", "differences": [], "count": 0}))
                    dirs.append(directory)
                code, fork = self.run_main("fork", *dirs)
                self.assertEqual((code, fork["refusals"], fork["training_eligible"]),
                                 (3, [reason], False))

    def clock_group(self, root, tiebreak, resign=()):
        """Real 4s forks; a resignation on the clock tick has priority over its tiebreak."""
        config = rl.scene(("knight", "knight"))
        config.update(limit_s=4, systems={"endgame": {
            "time": {"tiebreak": tiebreak}, "score": {"weights": {"units": 1}}}})
        parent = Session.scenario(config, manual=(1, 2), interval=1)
        producer = next(u.id for u in parent.observe(1).own if u.kind == "barracks")
        foe = parent.observe(2).own[0].id
        origins = root / "origins.json"
        origins.write_text(json.dumps(rl.scene_origins()))
        dirs, ends = [], []
        for n, item in enumerate(("militia", "spearman", None)):
            game = parent.fork(manual=(1, 2))
            game.step({1: [Order(producer, "train", item=item)] if item else [], 2: []}, ticks=1)
            while not game.done:
                quit_now = n in resign and game.turn.tick + 1 == game._world.limit
                game.step({1: [], 2: [Order(foe, "resign")] if quit_now else []}, ticks=1)
            # detail=False: status/winners alone would conceal a clock tiebreak.
            raw = game._world.outcome
            self.assertNotIn("reason", raw)
            archive, directory = root / f"{n}.json", root / f"export{n}"
            archive.write_bytes(game.dumps())
            args = ("--archive", archive, "--origins", origins, "--family", "clock-29")
            rc, row = self.run_main("export", *args, "--output", directory)
            self.assertEqual(rc, 0, row)
            end = row["terminal"]
            self.assertEqual((end["status"], end["winners"], end["tick"]),
                             (raw["status"], raw["winners"], 16))
            self.assertIs(row["training_eligible"], False)
            reason = game._world.systems.endgame.reason
            self.assertEqual(end["reason"], reason)
            genuine = n in resign
            self.assertIs(end["decided"], genuine)
            for audit in row["audit"].values():
                self.assertEqual(audit["value"], [] if genuine else ["terminal_timeout"])
                self.assertEqual("terminal_timeout" in audit["q"], not genuine)
                self.assertNotIn("terminal_timeout", audit["policy"]["refusals"])
            self.assertEqual(self.run_main("verify", *args, "--evidence", directory),
                             (0, {"status": "MATCH", "differences": [], "count": 0}))
            dirs.append(directory)
            ends.append(end)
        rc, fork = self.run_main("fork", *dirs)
        refused = len(resign) != 3
        expected = {"fork_undecided"} if refused else set()
        if resign and len(resign) != 3:
            # Some branches received a different later external command.
            # Natural resignations remain genuine individual endings.
            expected.add("fork_continuation_unverified")
        self.assertEqual((rc, set(fork["refusals"])), (3, expected) if expected else (0, set()))
        self.assertIs(fork["training_eligible"], False)
        self.assertEqual([b["terminal"] for b in fork["branches"]], ends)
        self.assertEqual([[p["cost"] for p in b["payments"]] for b in fork["branches"]],
                         [[[60, 0, 20, 0]], [[35, 25, 0, 0]], []])
        return ends

    def test_score_at_clock_keeps_the_engine_winner_but_refuses_value_and_q(self):
        with tempfile.TemporaryDirectory() as root:
            ends = self.clock_group(Path(root), "score")
            self.assertEqual([(e["status"], e["winners"], e["reason"]) for e in ends],
                             [("win", [2], "score")] * 3)

    def test_draw_at_clock_keeps_the_engine_draw_but_refuses_value_and_q(self):
        with tempfile.TemporaryDirectory() as root:
            ends = self.clock_group(Path(root), "draw")
            self.assertEqual([(e["status"], e["winners"], e["reason"]) for e in ends],
                             [("draw", [], "time")] * 3)

    def test_one_clock_branch_refuses_two_real_resignations_on_the_same_tick(self):
        with tempfile.TemporaryDirectory() as root:
            ends = self.clock_group(Path(root), "score", resign=(0, 2))
            self.assertEqual([e["reason"] for e in ends], ["resign", "score", "resign"])

    def test_three_genuine_resignations_at_the_limit_remain_decided(self):
        with tempfile.TemporaryDirectory() as root:
            ends = self.clock_group(Path(root), "score", resign=(0, 1, 2))
            self.assertEqual([(e["winners"], e["reason"]) for e in ends], [([1], "resign")] * 3)

    def test_old_or_unknown_reason_cannot_be_a_decided_fork(self):
        for reason in (None, "unrecognised", "score", "time"):
            with self.subTest(reason=reason):
                rows = referees()
                terminal = rows[0]["terminal"]
                self.assertTrue(terminal["decided"])
                if reason is None:
                    terminal.pop("reason")  # legacy archive export, before this correction
                else:
                    terminal["reason"] = reason
                self.assertEqual(rl.compare_forks(rows)["refusals"], ["fork_undecided"])

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits; Windows needs a restricted ACL")
    def test_export_permissions_and_non_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "private"
            old = os.umask(0o022)
            try:
                rl.write(group()[1][0], directory)
            finally:
                os.umask(old)
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
            files = {p.name: p.read_bytes() for p in directory.iterdir()}
            self.assertEqual(set(files), {"referee.json", "inputs-seat1.json", "inputs-seat2.json"})
            self.assertTrue(all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in directory.iterdir()))
            with self.assertRaises(FileExistsError):
                rl.write(group()[1][1], directory)
            self.assertEqual(files, {p.name: p.read_bytes() for p in directory.iterdir()})

    def test_no_archive_is_blocked(self):
        self.assertEqual(self.run_main("export", "--output", "unused"), (3, {
            "status": "BLOCKED", "reason": "no_archive", "training_eligible": False}))
        self.assertFalse(Path("unused").exists())
        self.assertEqual(self.run_main("verify", "--evidence", "x", "--archive", "missing")[0], 3)

    def test_export_verify_and_fork_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "origins.json").write_text(json.dumps(rl.scene_origins()), encoding="utf8")
            options = ["--family", "public-raid-29", "--origins", tmp / "origins.json"]
            for i, blob in enumerate(group()[0][:2]):
                (tmp / f"{i}.json").write_bytes(blob)
                code, _ = self.run_main("export", "--archive", tmp / f"{i}.json", *options,
                                        "--output", tmp / f"e{i}")
                self.assertEqual(code, 0)
            self.assertEqual(sorted(p.name for p in (tmp / "e0").iterdir()),
                             ["inputs-seat1.json", "inputs-seat2.json", "referee.json"])
            check = ("verify", "--archive", tmp / "0.json", *options, "--evidence")
            self.assertEqual(self.run_main(*check, tmp / "e0")[1]["status"], "MATCH")
            self.assertEqual(self.run_main(*check, tmp / "e1")[0], 1)
            self.assertEqual(self.run_main("fork", tmp / "e0", tmp / "e1")[0], 0)
            self.assertEqual(self.run_main("fork", tmp / "e0")[0], 3)
            code, result = self.run_main("export", "--archive", tmp / "0.json", "--output", tmp / "e0")
            self.assertEqual((code, result["status"]), (2, "INVALID"))
            # Inputs of another match cannot be slipped under a referee record.
            (tmp / "e0" / "inputs-seat1.json").write_bytes(
                (tmp / "e1" / "inputs-seat1.json").read_bytes())
            self.assertEqual(self.run_main(*check, tmp / "e0")[0], 2)

    def test_smoke_in_a_new_process(self):
        result = subprocess.run(
            [sys.executable, "-E", "-S", "-B", "-m", "tools.rl_training_eligibility", "smoke"],
            cwd=ROOT, capture_output=True, timeout=110)
        self.assertEqual(result.returncode, 0, result.stderr[-600:])
        report = json.loads(result.stdout)
        self.assertEqual((report["status"], report["repeat_stable"], report["replay_verified"]),
                         ("PASS", True, True))
        self.assertEqual(report["cross_repository"]["status"], "BLOCKED")
        exports = [r for foes, seed in ((("ram", "scout"), 29), (("ram",), 31))
                   for mirror in (False, True)
                   for r in referees(foes=foes, seed=seed, mirror=mirror)]
        self.assertEqual(report["evidence_sha256"], rl.digest(exports))  # same in both processes


@unittest.skipUnless(BOT, "set AOE2_BOT_ROOT to check the AOE2_BOT contract")
class HandoffTests(unittest.TestCase):
    """AOE2_BOT's own functions must read these facts and refuse the same defects."""
    @classmethod
    def setUpClass(cls):
        sys.path.append(str(Path(BOT).resolve()))
        from training.loop import branches, protocol, splits, trace
        cls.bot = dict(branches=branches, protocol=protocol, splits=splits, trace=trace)

    def manifest(self, rows, salt="public-handoff"):
        return [dict(family=r["family"], seed=r["seed"], match=r["match"], source="sim-branch",
                     split=self.bot["splits"].partition(r["family"], salt)) for r in rows
                for _ in r["audit"]]

    def test_partitions(self):
        check = self.bot["splits"].check
        rows = [r for foes, seed in ((("ram", "scout"), 29), (("ram",), 31))
                for mirror in (False, True) for r in referees(foes=foes, seed=seed, mirror=mirror)]
        report = check(self.manifest(rows), salt="public-handoff")
        self.assertEqual((report["families"], report["matches"]), (2, 12))
        for field, value in (("family", "other"), ("seed", 30)):
            with self.subTest(field):
                changed = deepcopy(rows)
                changed[0][field] = value
                self.assertTrue(rl.audit_set(changed)[0]["refusals"])
                with self.assertRaises(ValueError):
                    check(self.manifest(changed), salt="public-handoff")

    def test_endings(self):
        outcome = self.bot["protocol"].outcome
        for rows in (referees(), referees(foes=("ram",), seed=31)):
            for r in rows:
                end = r["terminal"]
                self.assertEqual(outcome(end["status"], end["winners"], 1) == "unresolved",
                                 not end["decided"])
        with self.assertRaises(ValueError):
            outcome("running", [], 1)  # terminal_truncated here

    def test_payments_match_the_bot_ledger(self):
        for blob, evidence in zip(*group(), strict=True):
            game = Session.loads(blob)
            views = {k: seat_frames(blob, k) for k in game.seats}
            ledger = self.bot["trace"].Ledger([views[k][0].view for k in game.seats])
            for turn in evidence["referee"]["turns"]:
                i, mark = turn["turn"], len(ledger.rows)
                for seat, row in turn["seats"].items():
                    trace = dict(issued=row["orders"], overridden=[], override_causes=[],
                                 rally=None)
                    ledger.submit(int(seat), row["decision"], views[int(seat)][i].view, trace,
                                  views[int(seat)][i + 1].receipts)
                last = i + 1 == len(evidence["referee"]["turns"])
                stop = turn["tick"] + turn["ticks"]
                events = [e for e in game.referee_events() if turn["tick"] <= e["tick"]
                          and (last or e["tick"] < stop) and e["event"] != "spawn"]
                ledger.observe(ledger.rows[mark:], events, [])
            mine = [(row["decision"], p["tick"], p["cost"], p["completed"])
                    for t in evidence["referee"]["turns"] for row in t["seats"].values()
                    for p in row["payments"] if p["status"] == "paid"]
            self.assertEqual(mine, [(j["decision"], j["paid"], j["cost"], j["completed"])
                                    for j in ledger.jobs])

    def test_sibling_groups(self):
        branches, outcome = self.bot["branches"], self.bot["protocol"].outcome
        # The newer BOT's terminal-consistency contract uses the actual
        # recording's final checksum and stopping tick. Exercise that contract
        # with verified referee facts, NOT made-up BOT observations or menus.
        def facts(referees, fork):
            result = []
            for r in referees:
                end = r["terminal"]
                target = outcome(end["status"], end["winners"], fork["seat"]) if end[
                    "decided"] else "unresolved"
                result.append(dict(final=r["match"], stop=end["tick"], seat=fork["seat"],
                                   family=r["family"], seed=r["seed"], target=target,
                                   split=self.bot["splits"].partition(r["family"], "public-handoff")))
            return result

        rows = referees()
        good = rl.compare_forks(rows)
        decided = facts(rows, good)
        self.assertEqual(good["refusals"], [])
        self.assertTrue(all(branches.terminal(r["target"]) is not None for r in decided))
        branches.consistent(decided)
        # One recording only has one ending per seat. A deliberately
        # contradictory test claim must be rejected by BOT's real guard.
        wrong = dict(decided[0], target="loss" if decided[0]["target"] == "win" else "win")
        with self.assertRaisesRegex(ValueError, "contradictory terminal evidence"):
            branches.consistent([*decided, wrong])

        rows = referees(foes=("ram",), seed=31)
        open_group = rl.compare_forks(rows)
        uncertain = facts(rows, open_group)
        branches.consistent(uncertain)
        self.assertTrue(any(branches.terminal(r["target"]) is None for r in uncertain))
        self.assertEqual(open_group["refusals"], ["fork_undecided"])
        self.assertIn("fork_missing", rl.compare_forks(rows[:1])["refusals"])
        # Neither group is a BOT training row: no lawful menu or intervention
        # encoding is available from this exporter, even for resolved arms.
        for fork, group in ((good, decided), (open_group, uncertain)):
            self.assertIs(fork["training_eligible"], False)
            with self.assertRaises(ValueError):
                branches.paired_labels(group)


def seat_frames(blob, seat):
    frames = []
    rl.reconstruct(Session, json.loads(blob), rl.Limits(), capture=(seat, frames))
    return frames


if __name__ == "__main__":
    unittest.main()
