"""Who directs a gatherer after commands from two callers, in the order the World carried them out.

Every command here goes through ``World.issue`` and every receipt is the World's own, passed on
unchanged, not at all, twice or too late. Each play runs for both seats, in Python and, if
``SIM_NATIVE_LIBRARY`` is set, with all Rust modules together.
"""
from __future__ import annotations

from copy import copy, deepcopy
from dataclasses import asdict
import json
import pickle
import unittest

from sim import Order
from sim.model import Row
from sim.native import unified
from sim.per import Seat, host_snapshot
from sim.per.host_controller import HostController, SHARES
from sim.reach import held_up
from sim.session import Receipt, Session, codec, graph
from sim.session.orders import executed
from sim.tests.test_gather_access import Bench, FACTORIES, GAP, LIBRARY, NEAR, FAR, RULES, Scene, W, H, legacy, mirrored
from sim.tests.test_host_vm import script


class Desk(Bench):
    """The helper's batch and its receipts are separate steps, so others can act in between."""

    def propose(self, *, idle=False):
        self.view = self.s.w.observe(self.s.seat)
        self.batch = tuple((self.bot.allocate_idle if idle else self.bot)(self.view))
        return self.batch

    def issue(self, extra=()):
        rows = self.s.w.issue({self.s.seat: (*self.batch, *extra)})
        self.rows = rows[:len(self.batch)]
        return [row[2] for row in rows]

    def acknowledge(self, rows=None, tick=None):
        self.bot.acknowledge(self.view.tick if tick is None else tick, self.rows if rows is None else rows)

    def step(self, ticks=1):
        for _ in range(ticks):
            self.s.w.step()

    def seen(self):
        """All that an outsider could compare, without the receipts."""
        w, view = self.s.w, self.s.w.observe(self.s.seat)
        return w.checksum(), w.events, repr(view), view.commands

    def mind(self):
        return deepcopy((self.bot.state.memory, self.bot.support.attempts))

    def ends(self, seconds=110):
        """The near site is shut. Where does everybody end up, and what have they delivered?"""
        self.s.shut([GAP])
        self.s.run(seconds, bot=self.bot)
        return self.s.tasks(), self.moves, [self.delivered(i) for i in range(len(self.s.crew))]


def interleaved(seat, sequence):
    """One tick, one worker, the same order. ``h`` is the helper's command, ``x`` somebody else's."""
    b = Desk(seat, workers=1)
    b.propose()
    assert b.batch == (b.order(0, "near"),)
    b.reasons = [b.issue()[0] if who == "h" else b.outside(0, "near") for who in sequence]
    b.acknowledge()
    b.before = b.seen()
    b.serial = getattr(b.rows[0], "serial", None)
    b.step()
    return b


def refused(seat, *, acknowledge):
    """The World refuses the helper, then accepts the same order from somebody else."""
    b = Desk(seat, workers=1)
    b.propose()
    b.reasons = [*b.issue([b.order(0, "near")]), b.outside(0, "near")]
    if acknowledge:
        b.acknowledge()
    b.step()
    return b


def silent_move(seat, *, refuse, outside=False):
    """The helper's worker is to leave a shut site. Nobody passes on what the World answered."""
    b = Desk(seat, workers=1)
    b.s.run(6, bot=b.bot)
    b.s.shut([GAP])
    b.step()
    b.propose()
    b.reasons = b.issue([b.order(0, "far")] if refuse else ())
    if outside:
        b.reasons.append(b.outside(0, "far"))
    b.step()
    b.propose()
    b.after = dict(tasks=b.s.tasks(), moves=b.moves, owned=set(b.owned), batch=b.batch,
                   cooling=set(b.bot.support.attempts.moved))
    b.issue(), b.acknowledge(), b.step()
    b.s.run(110, bot=b.bot)
    return b


class OrderTests(unittest.TestCase):
    @mirrored
    def test_the_command_accepted_last_decides_and_nothing_else_tells_them_apart(self, seat):
        ours, theirs = interleaved(seat, "xh"), interleaved(seat, "hx")
        self.assertEqual((ours.reasons, theirs.reasons), (["", ""], ["", ""]))
        self.assertEqual(ours.before, theirs.before)
        self.assertEqual([n for _, n, _ in ours.before[3]], [2])
        self.assertEqual((ours.serial, theirs.serial), ((2, 1), (1, 1)))
        self.assertEqual(ours.rows, theirs.rows)

        tasks, moves, (wood,) = ours.ends()
        self.assertEqual((tasks, moves), (["far"], 1))
        self.assertGreaterEqual(wood, 10)
        self.assertEqual((theirs.ends(), theirs.owned), ((["near"], 0, [0]), {}))
        self.assertEqual(held_up(theirs.s.w, theirs.s.w.units[theirs.s.crew[0]]), "site")

    @mirrored
    def test_any_number_of_commands_around_it(self, seat):
        for sequence, last in (("xxh", True), ("xhx", False), ("hxx", False), ("h", True)):
            b = interleaved(seat, sequence)
            self.assertEqual(b.ends(12)[:2], (["far"], 1) if last else (["near"], 0), sequence)

    @mirrored
    def test_a_later_outside_command_ends_a_claim_that_was_won_second(self, seat):
        b = interleaved(seat, "xh")
        b.s.run(6, bot=b.bot)
        self.assertEqual(set(b.owned), set(b.s.crew))
        self.assertEqual(b.outside(0, "near"), "")
        self.assertEqual((b.ends(), b.owned), ((["near"], 0, [0]), {}))

    @mirrored
    def test_somebody_elses_worker_goes_on_by_itself_once_the_way_is_open_again(self, seat):
        b = interleaved(seat, "hx")
        self.assertEqual(b.ends(30), (["near"], 0, [0]))
        b.s.open(GAP)
        b.s.run(90, bot=b.bot)
        self.assertEqual((b.s.tasks(), b.moves, b.s.left("far")), (["near"], 0, 400))
        self.assertGreaterEqual(b.delivered(0), 10)

    @mirrored
    def test_changes_elsewhere_or_out_of_sight_move_no_control(self, seat):
        for sequence, owned in (("xh", 1), ("hx", 0)):
            b = interleaved(seat, sequence)
            b.s.run(6, bot=b.bot)
            marks = dict(b.bot.state.memory["helper_marks"])
            b.s.shut([(40, 3)])
            b.s.w.spawn(b.s.foe, "wall", b.s.at(44.5, 3.5))
            b.s.run(9, bot=b.bot)
            self.assertEqual((len(b.owned), b.bot.state.memory["helper_marks"]), (owned, marks))
            self.assertEqual((b.s.tasks(), b.moves), (["near"], 0))

    @mirrored
    def test_the_other_seat_learns_nothing(self, seat):
        views = [b.s.w.observe(b.s.foe) for b in (interleaved(seat, "h"), interleaved(seat, "xh"))]
        self.assertEqual(views[0], views[1])
        self.assertEqual([v.commands for v in views], [(), ()])


class ReceiptTests(unittest.TestCase):
    """Without the receipt of its own command the helper gains nothing."""

    @mirrored
    def test_a_missing_receipt_is_never_replaced_by_an_equal_order(self, seat):
        for acknowledge in (True, False):
            b = refused(seat, acknowledge=acknowledge)
            self.assertEqual(b.reasons, ["conflict", "conflict", ""])
            self.assertEqual((b.ends(), b.owned), ((["near"], 0, [0]), {}))

    @mirrored
    def test_a_missing_receipt_of_an_accepted_command_gives_nothing_either(self, seat):
        b = Desk(seat, workers=1)
        b.propose()
        self.assertEqual(b.issue(), [""])
        b.step()
        self.assertEqual((b.ends(), b.owned), ((["near"], 0, [0]), {}))

    @mirrored
    def test_a_refusal_without_receipt_leaves_the_old_claim(self, seat):
        """No command at all was accepted, and the count of the unit proves it."""
        b = silent_move(seat, refuse=True)
        worker, = b.s.crew
        self.assertEqual(b.reasons, ["conflict", "conflict"])
        self.assertEqual((b.after["tasks"], b.after["moves"], b.after["owned"], b.after["cooling"]),
                         (["near"], 0, {worker}, set()))
        self.assertEqual(b.after["batch"], (b.order(0, "far"),))
        self.assertEqual((b.s.tasks(), b.moves), (["far"], 1))
        self.assertGreaterEqual(b.delivered(0), 10)

    @mirrored
    def test_a_script_command_without_receipt_takes_over_only_if_it_was_accepted(self, seat):
        for refuse in (True, False):
            b = Desk(seat, workers=1, text="""(defrule (game-time >= 4) => (up-full-reset-search)
                  (up-find-local c: villager c: 1) (up-target-point 0 action-stop -1 -1) (disable-self))""")
            b.s.run(3, bot=b.bot)
            b.step(8 - b.s.w.tick)
            mine = dict(b.owned)
            self.assertEqual([o.verb for o in b.propose()], ["idle"])
            self.assertEqual((len(mine), b.owned), (1, {}))
            b.issue([Order(b.s.crew[0], "idle")] if refuse else ())
            # Somebody restores what the helper had ordered. That is not the helper's command.
            if not refuse:
                self.assertEqual(b.outside(0, "near"), "")
            b.step()
            b.propose()
            self.assertEqual((b.owned, b.s.tasks()), (mine if refuse else {}, ["near"]))

    @mirrored
    def test_a_move_without_receipt_is_not_counted_whoever_made_it(self, seat):
        for outside in (False, True):
            b = silent_move(seat, refuse=outside, outside=outside)
            self.assertEqual(b.reasons, ["conflict", "conflict", ""] if outside else [""])
            self.assertEqual(b.after, dict(tasks=["far"], moves=0, owned=set(), batch=(), cooling=set()))
            self.assertEqual((b.s.tasks(), b.moves, b.owned), (["far"], 0, {}))

    @mirrored
    def test_a_second_call_changes_nothing(self, seat):
        b = Desk(seat, workers=1)
        b.propose(), b.issue(), b.acknowledge()
        b.outside(0, "near")
        mind = b.mind()
        with self.assertRaises(ValueError):
            b.acknowledge()
        self.assertEqual(b.mind(), mind)
        b.step()
        self.assertEqual((b.ends(), b.owned), ((["near"], 0, [0]), {}))

    @mirrored
    def test_a_batch_that_was_issued_twice_belongs_to_the_receipt_that_was_passed_on(self, seat):
        for keep, owned in ((0, 0), (1, 1)):
            b = Desk(seat, workers=1)
            b.propose()
            rows = [(b.issue(), b.rows)[1] for _ in range(2)]
            b.acknowledge(rows[keep])
            b.step()
            b.propose()
            self.assertEqual(len(b.owned), owned)

    @mirrored
    def test_a_receipt_after_the_next_scan_is_refused(self, seat):
        b = Desk(seat, workers=1)
        b.propose(), b.issue()
        rows, tick = b.rows, b.view.tick
        b.step()
        b.propose()
        mind = b.mind()
        for when in (tick, b.view.tick):    # outdated, or presented as the answer to the new scan
            with self.assertRaises(ValueError):
                b.acknowledge(rows, when)
        self.assertEqual((b.mind(), b.owned), (mind, {}))

    @mirrored
    def test_old_rows_do_not_answer_a_new_batch(self, seat):
        """The World refuses a move. The caller repeats the rows of the first, accepted command."""
        b = Desk(seat, workers=1)
        b.propose(), b.issue(), b.acknowledge()
        rows, marks = b.rows, dict(b.bot.state.memory["helper_marks"])
        b.step(5)
        b.s.shut([GAP])
        b.step()
        self.assertEqual(b.propose(), (b.order(0, "far"),))
        self.assertEqual(b.issue([b.order(0, "far")]), ["conflict"] * 2)
        mind = b.mind()
        with self.assertRaisesRegex(ValueError, "stale"):
            b.acknowledge(rows)
        self.assertEqual(b.mind(), mind)
        b.acknowledge()
        self.assertEqual((b.bot.state.memory["helper_marks"], b.moves), (marks, 0))

    @mirrored
    def test_a_receipt_after_the_next_worker_pass_gives_no_control(self, seat):
        """The scan's rows arrive when a pass between scans has its own batch on the way."""
        b = Desk(seat, workers=1, text="""(defrule (true) => (up-full-reset-search)
              (up-find-local c: villager c: 1) (up-target-point 0 action-stop -1 -1) (disable-self))""")
        b.s.w.issue({seat: (Order(b.s.crew[0], "move", point=b.s.at(13, 14)),)})
        self.assertEqual([o.verb for o in b.propose()], ["idle"])
        b.issue()
        rows, tick = b.rows, b.view.tick
        b.step()
        self.assertEqual(b.propose(idle=True), (b.order(0, "near"),))
        self.assertEqual(b.issue([b.order(0, "near")]), ["conflict"] * 2)
        b.acknowledge(rows, tick)
        self.assertEqual((b.owned, b.outside(0, "near")), ({}, ""))
        b.acknowledge()
        b.step()
        self.assertEqual((b.ends(), b.owned), ((["near"], 0, [0]), {}))

    @mirrored
    def test_bare_rows_claim_only_what_they_prove(self, seat):
        """Rows without a serial, for example after JSON, still say accepted or refused."""
        for sequence, owned in (("h", 1), ("hx", 0), ("xh", 0)):
            b = Desk(seat, workers=1)
            b.propose()
            for who in sequence:
                b.issue() if who == "h" else b.outside(0, "near")
            b.acknowledge(json.loads(json.dumps(b.rows)))
            b.step()
            b.propose()
            self.assertEqual(len(b.owned), owned, sequence)

    @mirrored
    def test_the_book_without_the_setting_keeps_its_bookkeeping(self, seat):
        b = Desk(seat, workers=1, book=legacy())
        b.propose(), b.issue(), b.acknowledge()
        self.assertEqual(b.owned, {b.s.crew[0]: b.order(0, "near")})
        self.assertFalse({"helper_marks", "helper_pending"} & b.bot.state.memory.keys())


def shares_switch_scene(seat, *, book, mode):
    """Issue #100 B: shares(100 wood) -> external same-order takeover or conflict -> tick 5 shares(100 food).

    ``mode`` is ``'repeat'`` (external explicitly repeats the same gather order after acceptance)
    or ``'conflict'`` (helper's first order conflicts while external's same order is accepted).
    """
    text = """
        (defrule (game-time < 2) =>
          (set-strategic-number sn-wood-gatherer-percentage 100)
          (set-strategic-number sn-food-gatherer-percentage 0))
        (defrule (game-time >= 2) =>
          (set-strategic-number sn-wood-gatherer-percentage 0)
          (set-strategic-number sn-food-gatherer-percentage 100))
    """
    nodes = {"near": ("wood", NEAR, 400), "far": ("food", FAR, 400)}
    crew = [(14.5, 13.5), (14.5, 14.5)]
    s = Scene("wall", seat=seat, gap=True, policy=False, crew=crew, nodes=nodes)
    bot = HostController(
        script(text),
        Seat(seat, s.rows, {seat: s.home, s.foe: s.at(W - 3, H - 2)}, facing=s.facing),
        rules=RULES, book=book, auto_gather=SHARES, allow_approximate=True,
    )
    near0 = Order(s.crew[0], "gather", s.key("near"))
    near1 = Order(s.crew[1], "gather", s.key("near"))
    far1 = Order(s.crew[1], "gather", s.key("far"))
    # Initial tick (tick 1 after Scene's scouting step): shares = 100% wood.
    view0 = s.w.observe(seat)
    batch0 = tuple(bot(view0))
    assert set(batch0) == {near0, near1}, batch0
    if mode == "repeat":
        rows0 = s.w.issue({seat: batch0})
        bot.acknowledge(view0.tick, rows0)
        # External caller explicitly re-sends the exact same gather order for worker 0.
        ext_rows = s.w.issue({seat: (near0,)})
        reasons0 = [r[2] for r in (*rows0, *ext_rows)]
    else:
        assert mode == "conflict"
        rows0 = s.w.issue({seat: (*batch0, near0)})
        bot.acknowledge(view0.tick, rows0[:len(batch0)])
        ext_rows = s.w.issue({seat: (near0,)})
        reasons0 = [r[2] for r in (*rows0, *ext_rows)]
    # Advance to tick 5 (game-time >= 2 at hz=2) where shares switch to 100% food.
    while s.w.tick < 5:
        s.w.step()
    view5 = s.w.observe(seat)
    batch5 = tuple(bot(view5))
    rows5 = s.w.issue({seat: batch5})
    bot.acknowledge(view5.tick, rows5)
    s.w.step()
    return dict(
        bot=bot, s=s, reasons0=reasons0, batch5=batch5, expected=(far1,),
        tasks=s.tasks(), owned=dict(bot.state.memory.get("helper_orders", {})),
        checksum=s.w.checksum(), events=s.w.events,
    )


class SharesLegacyBookTests(unittest.TestCase):
    """auto_gather='shares' always uses receipt/serial ownership, even on legacy books without gather_access."""

    @mirrored
    def test_shares_on_legacy_book_protects_external_worker_on_repeat_and_conflict(self, seat):
        for mode in ("repeat", "conflict"):
            with self.subTest(mode=mode):
                old = shares_switch_scene(seat, book=legacy(), mode=mode)
                new = shares_switch_scene(seat, book=None, mode=mode)
                self.assertIsNone(old["bot"].support.gather_access)
                self.assertIsNone(old["bot"].support.attempts)
                self.assertIsNotNone(new["bot"].support.gather_access)
                expected_reasons = ["", "", ""] if mode == "repeat" else ["conflict", "", "conflict", ""]
                for res in (old, new):
                    self.assertEqual(res["reasons0"], expected_reasons)
                    # Only worker 1 (true helper worker) is reassigned to far (food); worker 0 stays on near (wood).
                    self.assertEqual(res["batch5"], res["expected"])
                    self.assertEqual(res["tasks"], ["near", "far"])
                    self.assertEqual(set(res["owned"]), {res["s"].crew[1]})

    @mirrored
    def test_shares_on_legacy_book_does_not_force_reachability_behavior(self, seat):
        """Legacy book with shares keeps receipt ownership without turning on gather_access routing."""
        s = Scene("cliff", seat=seat, policy=False, nodes={"near": ("wood", NEAR, 400), "far": ("wood", FAR, 400)})
        bot = HostController(
            script(Bench.WOOD),
            Seat(seat, s.rows, {seat: s.home, s.foe: s.at(W - 3, H - 2)}, facing=s.facing),
            rules=RULES, book=legacy(), auto_gather=SHARES, allow_approximate=True,
        )
        self.assertIsNone(bot.support.gather_access)
        batch = tuple(bot(s.w.observe(seat)))
        self.assertIsNone(bot.support.attempts)
        # Without gather_access, the legacy nearest-site choice still picks near even inside the cliff ring.
        self.assertEqual({o.target for o in batch}, {s.key("near")})

    @mirrored
    def test_allocate_idle_under_shares_on_legacy_book_uses_receipt_ownership(self, seat):
        text = """
            (defrule (true) =>
              (set-strategic-number sn-wood-gatherer-percentage 100)
              (up-full-reset-search) (up-find-local c: villager c: 2)
              (up-target-point 0 action-stop -1 -1) (disable-self))
        """
        s = Scene("wall", seat=seat, gap=True, policy=False, crew=[(14.5, 13.5), (14.5, 14.5)],
                  nodes={"near": ("wood", NEAR, 400), "far": ("food", FAR, 400)})
        bot = HostController(
            script(text),
            Seat(seat, s.rows, {seat: s.home, s.foe: s.at(W - 3, H - 2)}, facing=s.facing),
            rules=RULES, book=legacy(), auto_gather=SHARES, allow_approximate=True,
        )
        v0 = s.w.observe(seat)
        b0 = tuple(bot(v0))
        bot.acknowledge(v0.tick, s.w.issue({seat: b0}))
        s.w.step()
        v1 = s.w.observe(seat)
        b1 = tuple(bot.allocate_idle(v1))
        near0 = Order(s.crew[0], "gather", s.key("near"))
        rows1 = s.w.issue({seat: (*b1, near0)})
        bot.acknowledge(v1.tick, rows1[:len(b1)])
        self.assertEqual(s.w.issue({seat: (near0,)})[0][2], "")
        self.assertEqual(set(bot.state.memory["helper_orders"]), {s.crew[1]})


class SerialTests(unittest.TestCase):
    """The serial stands beside a receipt and changes none of its uses."""

    def test_rows_stay_plain_receipts(self):
        b = Desk(1, workers=2)
        near = b.order(0, "near")
        rows = b.s.w.issue({1: (near, b.order(1, "near"), b.order(1, "far")), 2: ()})
        plain = ((1, near.actor, ""),) + ((1, b.s.crew[1], "conflict"),) * 2
        self.assertEqual((rows, repr(rows), json.dumps(rows)), (plain, repr(plain), json.dumps(plain)))
        self.assertEqual((hash(rows), codec.digest(rows)), (hash(plain), codec.digest(plain)))
        self.assertEqual([r.serial for r in rows], [(1, 1), None, None])
        for same in (copy(rows[0]), deepcopy(rows[0]), pickle.loads(pickle.dumps(rows[0]))):
            self.assertEqual((type(same), same, same.serial), (Row, rows[0], (1, 1)))
        self.assertFalse(hasattr(tuple(rows[0]), "serial"))

    def test_settings_beside_the_task_have_none(self):
        w = Desk(1, workers=1, systems={"posture": {}}).s.w
        soldier = w.spawn(1, "militia", (12, 12))
        batch = [Order(soldier, "move", point=(14, 12)), Order(soldier, "stance", 1)]
        self.assertEqual([(r[2], r.serial) for r in w.issue({1: batch})], [("", (1, 1)), ("", None)])
        self.assertEqual([(r[2], r.serial) for r in w.issue({1: batch[1:]})], [("", None)])
        self.assertEqual(w.observe(1).commands, ((soldier, 1, 1),))

    def test_session_receipts_carry_it_and_records_do_not(self):
        s = Session.create("walled", {"access": True}, seed=4, interval=3, manual=(1,), factories=FACTORIES)
        worker = next(u.id for u in s.observe(1).own if u.kind == "villager")
        s.step({1: [Order(worker, "move", point=(12, 12))]})
        receipt, = s.receipts(1)
        self.assertEqual((receipt.accepted, receipt.serial), (True, (1, 0)))
        bare = Receipt(receipt.actor, receipt.verb, True, "")
        self.assertEqual((receipt, repr(receipt), asdict(receipt), hash(receipt)),
                         (bare, repr(bare), asdict(bare), hash(bare)))
        self.assertIsNone(bare.serial)
        for same in (copy(receipt), deepcopy(receipt), pickle.loads(pickle.dumps(receipt)),
                     s.fork().receipts(1)[0], executed(*asdict(receipt).values(), receipt.serial)):
            self.assertEqual((type(same), same, same.serial), (Receipt, receipt, (1, 0)))
        table = json.loads(codec.encode(graph.dump(s._last, classes=host_snapshot.CLASSES, inputs={})))
        self.assertEqual(graph.load(table, classes=host_snapshot.CLASSES, inputs={})[1][0].serial, (1, 0))
        self.assertEqual({type(r) for f in s._log for r in f["receipts"]}, {tuple})
        self.assertEqual(Session.loads(s.dumps(), factories=FACTORIES).checksum, s.checksum)

    def test_forks_and_snapshots_keep_both_orders_apart(self):
        for sequence in ("xh", "hx"):
            b = interleaved(1, sequence)
            options = dict(classes=host_snapshot.CLASSES, derived=host_snapshot.DERIVED,
                           inputs={"world": b.s.w.rules, **host_snapshot.named_inputs(1, b.bot)})
            table = json.loads(codec.encode(graph.dump([b.s.w, b.bot], **options)))
            fork, saved = deepcopy(b), deepcopy(b)
            saved.s.w, saved.bot = graph.load(table, **options)
            ends = [each.ends(30) for each in (b, fork, saved)]
            self.assertEqual(ends, [ends[0]] * 3)
            self.assertEqual(ends[0][:2], (["far"], 1) if sequence == "xh" else (["near"], 0))
            self.assertEqual([each.result() for each in (fork, saved)], [b.result()] * 2)


@unittest.skipUnless(LIBRARY, "set SIM_NATIVE_LIBRARY to a library built from sim/native")
class NativeTests(unittest.TestCase):
    """The Rust command module settles the batches. The serials and all that follows are the same."""

    @mirrored
    def test_rust_and_python_tell_the_same_story(self, seat):
        self.assertEqual(unified.provenance(LIBRARY)["library"]["problems"], [])

        def ordered(sequence):
            b = interleaved(seat, sequence)
            return b.before, b.serial, b.reasons, b.ends(), b.result()

        def missed(acknowledge):
            b = refused(seat, acknowledge=acknowledge)
            return b.reasons, b.ends(), b.result()

        def silent(**how):
            b = silent_move(seat, **how)
            return b.reasons, b.after, b.delivered(0), b.result()

        def shares_play(book, mode):
            res = shares_switch_scene(seat, book=book, mode=mode)
            return res["reasons0"], res["batch5"], res["tasks"], set(res["owned"]), res["checksum"], res["events"]

        plays = (lambda: ordered("xh"), lambda: ordered("hx"), lambda: missed(True), lambda: missed(False),
                 lambda: silent(refuse=True), lambda: silent(refuse=True, outside=True), lambda: silent(refuse=False),
                 lambda: shares_play(legacy(), "repeat"), lambda: shares_play(legacy(), "conflict"),
                 lambda: shares_play(None, "repeat"), lambda: shares_play(None, "conflict"))
        for play in plays:
            expected = play()
            with unified.use_modules(LIBRARY) as kit:
                self.assertEqual(play(), expected)
            report = kit.report()
            self.assertEqual({row["backend"] for name, row in report.items() if name in ("core", "command")},
                             {"rust"}, report)


if __name__ == "__main__":
    unittest.main()
