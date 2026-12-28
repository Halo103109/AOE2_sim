"""Only an actual boarding event proves that a recalled villager got inside."""
import contextlib
from copy import deepcopy
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import Grid, Order, Slot, World
from sim.rules import digest
from tools import worker_recalls as audit


def event(tick, name, actor=12345, **payload):
    return dict(tick=tick, event=name, actor=actor, **payload)


def order(tick, verb, target=0, actor=12345, owner=1):
    return event(tick, "accepted", actor, verb=verb, target=target, owner=owner, reason="")


def start():
    return [event(0, "spawn", owner=1, kind_name="villager"),
            event(0, "spawn", 22, owner=1, kind_name="town_center"),
            event(0, "harvest_depleted", -301, resource="gold")]


def record(rows, tick=12):
    return dict(schema="sim.research.worker_windows.v1", role="referee", training_eligible=False,
                hz=2, from_tick=0, tick=tick, status="timeout", reconciliation=dict(ok=True, state_ok=True),
                event_count=len(rows), events=sha256(b"".join(bytes.fromhex(digest(e)) for e in rows)).hexdigest())


def totals(rows, **window):
    return audit.analyze(iter(rows), record(rows), **window)["seats"]["1"]


class RecallTests(unittest.TestCase):
    def test_ordered_same_tick_receipts_and_visible_totals_only(self):
        rows = start() + [
            order(1, "gather", -301), order(2, "stance"), order(2, "board", 22),
            event(3, "rejected", verb="move"), order(3, "idle"),
            order(3, "gather", -301), order(4, "board", 22),
            event(5, "delivery", target=22, amount=4, resource="wood"),
            event(5, "boarded", carrier=22), event(6, "unloaded", carrier=22),
            order(6, "idle"), order(7, "gather", -301), order(8, "board", 22)]
        r = audit.analyze(iter(rows), record(rows))
        self.assertIs(r["training_eligible"], False)
        self.assertIs(r["calibrated"], False)
        self.assertNotIn("12345", json.dumps(r))
        self.assertNotIn("-301", json.dumps(r))
        report = r["seats"]["1"]
        self.assertEqual((report["gathers"], report["after_depletion"], report["workers"]), (3, 3, 1))
        self.assertEqual(report["recalled"], 3)
        self.assertEqual(report["outcomes"], dict(entered=1, full=0, stopped=1, replaced=0, lost=0, pending=1))
        self.assertEqual(report["sent_again"], 1)
        self.assertEqual(report["outcomes"]["pending"], 1)
        self.assertEqual(report["recalled_with_delivery"], 1)

    def test_range_uses_history_but_no_future_or_partial_chains(self):
        rows = start() + [order(1, "gather", -301), order(2, "board", 22), order(3, "idle"),
                          order(4, "gather", -301), order(5, "board", 22), event(6, "boarded", carrier=22)]
        r = totals(rows, from_tick=2, until_tick=6)
        self.assertEqual((r["workers"], r["after_depletion"], r["recalled"], r["sent_again"]), (1, 1, 1, 0))
        self.assertEqual((r["outcomes"]["pending"], r["outcomes"]["entered"]), (1, 0))
        self.assertEqual(totals(rows, from_tick=4, until_tick=7)["outcomes"]["entered"], 1)
        self.assertEqual(totals(rows, from_tick=6)["recalled"], 0)

    def test_non_mineral_future_depletion_and_other_seat_do_not_count(self):
        rows = start() + [
            event(0, "spawn", 456, owner=2, kind_name="villager"),
            event(0, "harvest_depleted", -1, resource="food"), order(1, "gather", -1),
            order(2, "gather", -2), event(2, "harvest_depleted", -2, resource="stone"),
            order(3, "board", 22), order(3, "gather", -2, actor=456, owner=2),
            order(4, "gather", -301), event(5, "delivery", amount=2, resource="gold"), order(6, "board", 22)]
        a, b = audit.analyze(rows, record(rows))["seats"].values()
        self.assertEqual((a["gathers"], a["after_depletion"], a["recalled"]), (3, 1, 0))
        self.assertEqual((b["gathers"], b["after_depletion"], b["recalled"]), (1, 1, 0))

    def test_livestock_handle_can_collide_with_a_referee_mineral_id(self):
        rows = start() + [order(1, "gather", -301), order(1, "move", actor=-301), order(2, "board", 22),
                          order(3, "idle", actor=-301), event(4, "boarded", carrier=22),
                          event(4, "delivery", amount=1, resource="gold", target=22)]
        a = totals(rows)
        self.assertEqual((a["gathers"], a["after_depletion"], a["outcomes"]["entered"]), (1, 1, 1))
        self.assertEqual(a["recalled_with_delivery"], 1)
        for malformed in (order(5, "idle", 22, -301), order(5, "gather", -301, -1)):
            with self.assertRaises(ValueError):
                totals(rows + [malformed])

    def test_another_primary_order_or_a_delivery_breaks_a_repeat(self):
        rows = start() + [order(1, "gather", -301), order(2, "board", 22), order(3, "move"),
                          order(4, "gather", -301), order(5, "board", 22), order(6, "idle"),
                          event(7, "delivery", amount=1, resource="gold"), order(8, "gather", -301),
                          order(9, "board", 22), event(9, "death", owner=1, kind_name="villager")]
        a = totals(rows)
        self.assertEqual(a["sent_again"], 0)
        self.assertEqual(a["outcomes"], dict(entered=0, full=0, stopped=1, replaced=1, lost=1, pending=0))

    def test_wood_has_its_own_order_chain_and_is_never_counted_as_a_mine(self):
        rows = start() + [event(1, "harvest_depleted", -82, resource="wood"),
                          order(2, "gather", -82), order(3, "move"), order(4, "gather", -82),
                          order(5, "stance"), order(5, "attack", 22), order(6, "gather", -82),
                          event(7, "delivery", amount=1, resource="food"), order(8, "board", 22),
                          order(9, "gather", -82), order(10, "board", 22), order(11, "idle"),
                          order(12, "gather", -82)]
        self.assertEqual(totals(rows)["after_depletion"], 0)
        a = totals(rows, resource="wood")
        self.assertEqual((a["gathers"], a["after_depletion"], a["sent_again"]), (5, 5, 1))
        self.assertEqual(a["next_event"], dict(board=1, move=1, idle=0, attack=1, gather=0,
                                              delivery=1, lost=0, other=0, pending=1))
        with self.assertRaises(ValueError):
            totals(rows, resource="food")

    def test_full_ends_the_attempt_before_later_orders_and_delivery(self):
        rows = start() + [
            order(1, "gather", -301), order(2, "board", 22),
            event(3, "full", carrier=22), order(3, "idle"), order(3, "gather", -301),
            order(4, "board", 22), event(5, "full", carrier=22),
            event(5, "delivery", target=22, amount=4, resource="wood"),
            order(6, "gather", -301), order(7, "board", 22), event(8, "boarded", carrier=22)]
        r = totals(rows)
        self.assertEqual((r["recalled"], r["sent_again"], r["recalled_with_delivery"]), (3, 0, 0))
        self.assertEqual(r["outcomes"], dict(entered=1, full=2, stopped=0, replaced=0, lost=0, pending=0))
        self.assertEqual(sum(r["outcomes"].values()), r["recalled"])
        self.assertEqual(sum(r["next_event"].values()), r["after_depletion"])

    def test_full_is_not_a_refusal_or_a_future_result(self):
        rows = start() + [order(1, "gather", -301), order(2, "board", 22),
                          event(2, "rejected", verb="board", target=22, reason="cannot_board"),
                          event(3, "full", carrier=22), event(4, "death")]
        before = totals(rows, until_tick=3)
        self.assertEqual((before["outcomes"]["pending"], before["outcomes"]["full"]), (1, 0))
        after = totals(rows, from_tick=3)
        self.assertEqual((after["recalled"], after["outcomes"]["full"]), (0, 0))
        self.assertEqual((totals(rows)["outcomes"]["full"], totals(rows)["outcomes"]["lost"]), (1, 0))

    def test_full_with_wrong_or_missing_carrier_is_rejected_during_recall(self):
        rows = start() + [order(1, "gather", -301), order(2, "board", 22)]
        for data in ({}, {"carrier": 0}, {"carrier": True}, {"carrier": 23}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                totals(rows + [event(3, "full", **data)])

    def test_all_arrivals_are_separate_from_depleted_site_chains(self):
        rows = start() + [event(0, "spawn", 55, owner=1, kind_name="archer"),
                          order(1, "board", 22), event(2, "full", carrier=22),
                          event(2, "full", actor=55, carrier=22),
                          order(3, "board", 22), event(4, "full", carrier=22),
                          order(5, "board", 22), event(6, "boarded", carrier=22)]
        r = totals(rows)
        self.assertEqual(r["arrivals"], dict(entered=1, full=2, workers_full=1))
        self.assertEqual((r["recalled"], sum(r["outcomes"].values())), (0, 0))
        self.assertEqual(totals(rows, from_tick=2, until_tick=4)["arrivals"],
                         dict(entered=0, full=1, workers_full=1))
        self.assertEqual(totals(rows, resource="wood")["arrivals"], r["arrivals"])

    def test_real_world_order_and_board_events(self):
        w = World(Grid.plain(40, 30), [Slot(1), Slot(2)], hz=1, limit_s=200, trace=True,
                  systems={"shelter": {}, "construction": {}})
        tc = w.spawn(1, "town_center", (9, 10))
        w.spawn(2, "town_center", (33, 22))
        v = w.spawn(1, "villager", (11.5, 10.5))
        wood = w.resource("wood", (13.5, 12.5), 50)
        for o in (Order(v, "gather", w.resource_handle(1, wood)), Order(v, "board", tc)):
            self.assertEqual(w.issue({1: (o,)})[0][2], "")
        w.step()
        self.assertEqual(w.units[v].inside, tc)
        self.assertEqual((totals(w.events)["gathers"], totals(w.events)["recalled"]), (1, 0))

    def test_fail_closed_on_malformed_event_or_incomplete_input(self):
        rows = start() + [order(1, "gather", -301), order(2, "board", 22)]
        for row in [None, {}, event(3, "boarded", carrier=23), event(1, "rejected"),
                    event(True, "removed"), order(3, "gather", False), order(3, "idle", owner=2),
                    order(3, "idle", actor=404), event(13, "removed"), event(3, "spawn", owner=1, kind_name="villager")]:
            with self.subTest(bad=row), self.assertRaises(ValueError):
                totals(rows + [row])
        for field, value in [("from_tick", 1), ("tick", True), ("event_count", True), ("events", "bad"),
                             ("training_eligible", True), ("reconciliation", dict(ok=True, state_ok=False)),
                             ("status", "execution_error"), ("role", "seat"), ("schema", "unknown")]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                audit.analyze(rows, {**record(rows), field: value})
        for args in [(-1, 4), (True, 4), (2, 2), (3, 2), (2, 14), (0, False)]:
            with self.assertRaises(ValueError):
                totals(rows, from_tick=args[0], until_tick=args[1])

    def test_verify_full_digest_and_count_even_if_suffix_is_outside_window(self):
        rows = start() + [order(1, "gather", -301), order(2, "board", 22), order(2, "idle")]
        altered = deepcopy(rows)
        altered[-1]["verb"] = "move"
        for stream in (altered, rows[:-1], rows[:-2] + rows[-2:][::-1]):
            with self.assertRaises(ValueError):
                audit.analyze(stream, record(rows), until_tick=2)

    def test_cli_has_no_partial_output_or_private_path_on_failure(self):
        rows = start() + [order(1, "gather", -301)]
        with TemporaryDirectory() as folder:
            events, done = (Path(folder) / p for p in ("events.jsonl", "done.json"))
            done.write_text(json.dumps(record(rows)), encoding="utf8")
            text = "".join(json.dumps(row) + "\n" for row in rows)
            for suffix in ("", "\n", "{secret", '{"tick":0,"tick":2}\n'):
                events.write_text(text + suffix, encoding="utf8")
                buffer, errors = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(errors):
                    code = audit.main([str(events), str(done), "--from-tick", "1"])
                if not suffix:
                    self.assertEqual(code, 0)
                    self.assertEqual(json.loads(buffer.getvalue())["seats"]["1"]["after_depletion"], 1)
                else:
                    self.assertNotEqual(code, 0)
                    self.assertEqual(buffer.getvalue(), "")
                    self.assertNotIn(folder, errors.getvalue())
                    self.assertNotIn("secret", errors.getvalue())
