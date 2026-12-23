"""End-to-end fairness of team matches with synthetic PER/XS packages only.

Two sources of evidence are kept apart in every case. ``seat_row`` holds what
one seat may know: its own frame and observation. Names starting with
``referee`` read the world or script registers, are used in assertions only,
and are never handed to a package or used to choose a script's input.
"""
from collections import Counter
from dataclasses import asdict
import json
from unittest import TestCase

from sim import Grid, Order, Slot, World, contention
from sim.economy import audit
from sim.match import Match, openings, setup
from sim.per import host_restart
from sim.per.host_controller import for_match
from sim.per.host_match import Schedule, ScriptMatch
from sim.per.host_scenario import load_for_match
from sim.session import Limits, ReplayError, Session, codec
from sim.tests.test_host_match import local, simple

# PER number -> simulation seat. Numbers 2 and 4 are also valid seat ids that
# name somebody else, so a missing translation changes friends into enemies.
NUMBERS = {4: 1, 2: 3, 7: 2, 5: 4}
TEAMS = (1, 2, 1, 2)
ALLY = {4: 2, 2: 4, 7: 5, 5: 7}
# Rotating the ring by one start and the seats by one leaves every script number
# on the same ground with the same friends, under a different seat id.
MOVED = {1: 4, 2: 1, 3: 2, 4: 3}
CENTRE = (34, 34)
CADENCE = {4: 2, 7: 3, 2: 4, 5: 5}

COUNTER = """
int calls = 0;
int history = -1;
void Remember() {
    if (history == -1) { history = xsArrayCreateInt(2, 0, "own"); }
    calls = calls+1;
    xsArraySetInt(history, 1, xsArrayGetInt(history, 1) + calls);
    xsSetGoal(90, calls);
    xsSetGoal(91, xsArrayGetInt(history, 1));
}
"""


def patrol(prey="enemy"):
    """Scouts meet in the middle and attack the first visible scout of ``prey``."""
    rules = ["""
(defrule (true) => (xs-script-call "Remember") (generate-random-number 1000)
  (up-get-fact player-number 0 10) (up-get-fact random-number 0 16)
  (up-get-fact players-in-game ally 11) (up-get-fact players-in-game enemy 12)
  (up-find-player ally find-ordered 13) (up-find-player enemy find-ordered 14)
  (train villager))"""]
    for n in range(1, 9):
        rules.append(f"""
(defrule (true) => (set-goal {20+n} -1) (set-goal {30+n} 0))
(defrule (stance-toward player-{n} ally) => (set-goal {20+n} 0))
(defrule (stance-toward player-{n} enemy) => (set-goal {20+n} 3))
(defrule (player-computer player-{n}) => (set-goal {30+n} 1))""")
    rules.append(f"""
(defrule (true) => (set-goal 60 {CENTRE[0]}) (set-goal 61 {CENTRE[1]})
  (up-full-reset-search) (up-find-local c: 448 c: 5))""")
    for n in sorted(NUMBERS):
        rules.append(f"""
(defrule (stance-toward player-{n} {prey}) (not (player-number player-{n})) =>
  (set-strategic-number sn-focus-player-number {n}) (up-find-remote c: 448 c: 5))""")
    rules.append("""
(defrule (true) => (up-get-search-state 70))
(defrule (up-compare-goal 70 c:> 0) (up-compare-goal 72 c:> 0) =>
  (up-set-target-object 2 c: 0) (up-target-objects 1 action-default -1 -1))
(defrule (up-compare-goal 70 c:> 0) (up-compare-goal 72 c:== 0) =>
  (up-target-point 60 action-move -1 -1))""")
    return local("".join(rules), COUNTER)


def team_match(package, *, numbers=NUMBERS, moved=False, cadence=None, seed=5, stock=None, **options):
    """One package object on every seat. ``moved`` renames seats, not positions."""
    if moved:
        numbers = {n: MOVED[p] for n, p in numbers.items()}
    cadence = cadence or dict.fromkeys(numbers, 4)
    game = ScriptMatch(
        Match(teams=(2, 1, 2, 1) if moved else TEAMS, spacing=25, rotation=int(moved), stock=stock),
        {p: package for p in range(1, 5)}, numbers=numbers, seed=seed,
        schedules={numbers[n]: Schedule(every=k) for n, k in cadence.items()}, **options)
    return game, numbers


def local_id(uid):
    """Drop the owner's half of an engine id, so renamed seats are comparable."""
    return uid & 0xffffffff


def seat_row(game, seat, numbers, *, mirrored=False):
    """Only this seat's View, commands and receipts, in script player numbers."""
    names = {p: n for n, p in numbers.items()}
    frame = game.frame(seat)
    view = frame.view

    def where(p):
        # Mirroring adds one float subtraction per position. Everything else is exact.
        return round(2*CENTRE[0]-p[0] if mirrored else p[0], 9), round(p[1], 9)
    return dict(
        stock=view.stock, population=(view.pop, view.limit),
        own=[(local_id(u.id), u.kind, where(u.pos), u.hp, u.order.verb, u.queue) for u in view.own],
        seen=sorted((names[c.owner], c.kind, where(c.pos), c.hp) for c in view.visible),
        orders=[(local_id(o.actor), o.verb, o.item, o.point and where(o.point)) for o in frame.orders],
        receipts=[(local_id(r.actor), r.verb, r.accepted, r.reason) for r in frame.receipts])


def film(game, numbers, until, **options):
    rows = []
    while game.turn.tick < until:
        game.step()
        rows.append((game.turn.tick, {n: seat_row(game, p, numbers, **options)
                                      for n, p in numbers.items()}))
    return rows


def own(game, seat, kind):
    return [u for u in game.observe(seat).own if u.kind == kind]


def referee_goals(game, seat, *keys):
    return tuple(game.scan_summary(seat, goals=keys)["goals"].values())


class TeamBattleTests(TestCase):
    def test_sparse_numbers_choose_friends_and_targets(self):
        game, numbers = team_match(patrol())
        attacks = Counter()
        while game.turn.tick < 40:
            before = {p: game.observe(p) for p in numbers.values()}
            game.step()
            for n, p in numbers.items():
                # Resolve the handle in the view the script had, not in the referee's world.
                owners = {c.id: c.owner for c in before[p].visible}
                for order, receipt in zip(game.frame(p).orders, game.frame(p).receipts, strict=True):
                    if order.verb == "attack":
                        self.assertNotIn(owners[order.target], (p, numbers[ALLY[n]]))
                        self.assertTrue(receipt.accepted)
                        attacks[n] += 1
        self.assertEqual(set(attacks), set(NUMBERS))
        for n, p in numbers.items():
            with self.subTest(number=n):
                foes = sorted(set(NUMBERS) - {n, ALLY[n]})
                self.assertEqual(referee_goals(game, p, 10, 11, 12, 13, 14),
                                 (n, 1, 2, ALLY[n], foes[0]))
                stance = {k: -1 for k in range(1, 9)} | {n: 0, ALLY[n]: 0} | dict.fromkeys(foes, 3)
                self.assertEqual(referee_goals(game, p, *range(21, 29)), tuple(stance.values()))
                # Numbers 1 and 3 are real seat ids but not players in this lobby.
                self.assertEqual(referee_goals(game, p, *range(31, 39)),
                                 tuple(int(k in NUMBERS) for k in range(1, 9)))

        plain, same = team_match(patrol(), numbers={p: p for p in range(1, 5)})
        plain.step()
        # Seat 1 reads player-2 as an enemy here and as its ally above.
        self.assertEqual(referee_goals(plain, same[1], 22, 24), (3, 3))
        self.assertEqual(referee_goals(game, numbers[4], 22, 24), (0, 0))

    def test_the_same_attack_rule_cannot_hurt_an_ally(self):
        game, numbers = team_match(patrol("ally"))
        refused = set()
        while game.turn.tick < 40:
            game.step()
            for n, p in numbers.items():
                self.assertNotIn("attack", [o.verb for o in game.frame(p).orders])
                scan = game.scan_summary(p, goals=(72,))
                if scan["goals"][72] > 0:
                    # The friend was really found, so the refusal was exercised.
                    self.assertIn(("up-target-objects", "0", "no_eligible_direct_order"), scan["blocked"])
                    refused.add(n)
        self.assertEqual(refused, set(NUMBERS))
        self.assertEqual([u.hp for p in numbers.values() for u in own(game, p, "scout")], [45]*4)

    def test_side_swaps_follow_the_script_not_the_seat_id(self):
        first, numbers = team_match(patrol(), cadence=CADENCE)
        expected = film(first, numbers, 46)
        health = [[u[3] for u in row["own"] if u[1] == "scout"] for row in expected[-1][1].values()]
        self.assertLess(sum(map(len, health)), 4)       # deaths and damage took place
        self.assertTrue(any(0 < hp < 45 for group in health for hp in group))
        for label, kw in (("seat ids", dict(moved=True)), ("left and right", dict(reverse=True))):
            with self.subTest(swap=label):
                other, mapping = team_match(patrol(), cadence=CADENCE, **kw)
                actual = film(other, mapping, 46, mirrored="reverse" in kw)
                for (tick, a), (when, b) in zip(expected, actual, strict=True):
                    self.assertEqual((tick, a), (when, b))
                for n in NUMBERS:
                    keys = (10, 11, 12, 13, 14, 16, *range(21, 29), 70, 72, 90, 91)
                    self.assertEqual(referee_goals(first, numbers[n], *keys),
                                     referee_goals(other, mapping[n], *keys))
                self.assertNotEqual(first.report()["input_digest"], other.report()["input_digest"])
        # The comparison is sensitive to a schedule left behind on the old seat id.
        wrong = {n: CADENCE[m] for n, m in {4: 7, 7: 4, 2: 5, 5: 2}.items()}
        stale, mapping = team_match(patrol(), moved=True, cadence=wrong)
        self.assertFalse(film(stale, mapping, 34) == [r for r in expected if r[0] <= 34])


class ScheduleTests(TestCase):
    def test_each_seat_is_a_function_of_its_own_past_views(self):
        """Independent controllers fed only observe(seat) reproduce every command."""
        package = patrol()
        game, numbers = team_match(package, cadence=CADENCE)
        config = Match(teams=TEAMS, spacing=25)
        oracle = {}
        for n, p in numbers.items():
            script = load_for_match(package.source, package.entry, config, p, numbers=numbers)
            oracle[n] = for_match(script, config, p, numbers=numbers, seed=5)
        scans, fought = {n: [] for n in numbers}, set()
        while game.turn.tick < 40:
            tick = game.turn.tick
            views = {n: game.observe(p) for n, p in numbers.items()}
            game.step()
            self.assertEqual(game.turn.tick, min(k*(tick//k+1) for k in CADENCE.values()))
            for n, p in numbers.items():
                frame = game.frame(p)
                if tick % CADENCE[n]:
                    self.assertEqual((frame.orders, frame.receipts), ((), ()))
                    continue
                scans[n].append(tick)
                self.assertEqual(frame.orders, oracle[n](views[n]))
                self.assertEqual(game.scan_summary(p)["tick"], tick)
                fought.update(n for o in frame.orders if o.verb == "attack")
        self.assertEqual(fought, set(NUMBERS))
        rows = game.report()["scripts"]
        for n, p in numbers.items():
            self.assertEqual(scans[n], list(range(0, 40, CADENCE[n])))
            count = len(scans[n])
            # One shared Package, but calls and the running array sum stay per seat.
            self.assertEqual(referee_goals(game, p, 90, 91), (count, count*(count+1)//2))
            self.assertEqual(rows[str(p)]["scans"], count)
            self.assertEqual(rows[str(p)]["machine_digest"], host_restart.machine_digest(oracle[n]))
        self.assertEqual(len({r["machine_digest"] for r in rows.values()}), 4)

    def test_taunts_wait_for_the_recipient_scan_and_keep_the_sender_side(self):
        package = local("""
(defrule (true) => (up-get-fact game-time 0 1))
(defrule (taunt-detected any-ally 55) => (set-goal 2 1))
(defrule (taunt-detected player-7 55) => (set-goal 3 1))
(defrule (taunt-detected any-enemy 55) => (set-goal 4 1) (acknowledge-taunt any-enemy 55)
                                         (up-modify-goal 5 c:+ 1))""")
        # Seat 2 is script number 7. Seat 3 (number 2, every 4) hears it at tick 5.
        game, numbers = team_match(package, cadence=CADENCE, taunts={3: [(5, 2, 55)]})
        heard = {}
        while game.turn.tick < 13:
            game.step(ticks=1)
            for n, p in numbers.items():
                if referee_goals(game, p, 4) == (1,):
                    heard.setdefault(n, game.scan_summary(p)["tick"])
        self.assertEqual(heard, {2: 8})
        # Unwritten registers read -1, so one single increment gives 0.
        self.assertEqual(referee_goals(game, 3, 2, 3, 4, 5), (-1, 1, 1, 0))


class ReceiptTests(TestCase):
    def test_accepted_commands_pay_then_finish_then_unblock(self):
        game, numbers = team_match(local("""
(defrule (true) => (train villager))
(defrule (building-type-count-total house < 1) (can-build house) => (build house))
"""), cadence=dict.fromkeys(NUMBERS, 5))

        def finished(p):
            return game.report()["scripts"][str(p)]["completed"]     # referee events
        game.step()
        for p in numbers.values():
            view, frame = game.observe(p), game.frame(p)
            self.assertEqual([(r.verb, r.accepted) for r in frame.receipts], [("train", True), ("build", True)])
            self.assertEqual((view.stock, view.pop, view.limit), ((150, 175, 100, 150), 4, 5))
            self.assertEqual([u.finished for u in own(game, p, "house")], [False])
            self.assertEqual(own(game, p, "town_center")[0].queue, ("villager",))
            # A receipt is not a completion.
            self.assertEqual(finished(p), {})
        waited = Counter()
        while game.turn.tick < 65:
            game.step()
            for p in numbers.values():
                view, done = game.observe(p), finished(p)
                built = own(game, p, "house")[0].finished
                self.assertEqual(built, bool(done.get("constructed/house")))
                self.assertEqual(view.limit, 10 if built else 5)
                self.assertEqual(view.pop, 4+done.get("trained/villager", 0))
                trains = game.report()["scripts"][str(p)]["accepted"]["train/villager"]
                self.assertEqual(view.stock, (200-50*trains, 175, 100, 150))
                if ("train", "villager", "housing_required") in game.scan_summary(p)["blocked"]:
                    self.assertEqual(game.frame(p).orders, ())
                    waited[p] += 1
        self.assertTrue(all(waited[p] for p in numbers.values()))
        self.assertEqual({game.report()["scripts"][str(p)]["accepted"]["train/villager"]
                          for p in numbers.values()}, {2})


SITE = (28, 44)


def claim_site():
    """Enemies 4 and 7 stop either side of one plot, then found it on one tick."""
    return local(f"""
(defrule (true) => (set-goal 80 {SITE[0]}) (set-goal 81 {SITE[1]}) (set-goal 82 -1) (disable-self))
(defrule (player-number player-4) => (set-goal 82 {SITE[0]-4}) (set-goal 83 {SITE[1]}))
(defrule (player-number player-7) => (set-goal 82 {SITE[0]+4}) (set-goal 83 {SITE[1]}))
(defrule (up-compare-goal 82 c:> 0) => (up-full-reset-search) (up-find-local c: 83 c: 1))
(defrule (up-compare-goal 82 c:> 0) (game-time < 14) => (up-target-point 82 action-move -1 -1))
(defrule (up-compare-goal 82 c:> 0) (game-time >= 16) => (up-build-line 80 80 c: house) (disable-self))
""")


def rotating(book=None):
    return dict(book or openings(), rotate_orders=True)


def contested_site(moved, *, rotate=False, seed=5):
    """Return the match just after the tie, and each claimant's own evidence."""
    game, numbers = team_match(claim_site(), moved=moved, seed=seed,
                               book=rotating() if rotate else None)
    game.run(32)
    before = {n: game.observe(numbers[n]) for n in (4, 7)}
    game.step()
    return game, numbers, before


def market_book():
    book = openings()
    book["systems"] = {"exchange": {}}
    book["start"] = [*book["start"], ["market", 6, 6]]
    return book


def contested_market(moved, *, rotate=False, seed=5):
    book = rotating(market_book()) if rotate else market_book()
    game, numbers = team_match(local("(defrule (true) => (buy-commodity food) (disable-self))"),
                               moved=moved, book=book, seed=seed)
    game.step()
    return game, numbers


def decided(game, numbers, claimants):
    """The single claimant whose command was accepted, by script number."""
    receipts = {n: game.frame(numbers[n]).receipts for n in claimants}
    winners = [n for n, r in receipts.items() if len(r) == 1 and r[0].accepted]
    if any(len(r) != 1 for r in receipts.values()) or len(winners) != 1:
        raise RuntimeError(f"expected one simultaneous winner, got {receipts}")
    return winners[0]


# With seed 0, 1 and 2 these ties fall on both claimants of the plot.
SEEDS = (0, 1, 2)


class ContentionTests(TestCase):
    def test_contested_site_has_one_paid_owner_and_a_clean_refusal(self):
        for moved, rotate in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(moved=moved, rotate=rotate):
                game, numbers, before = contested_site(moved, rotate=rotate, seed=1)
                rows = {n: game.frame(numbers[n]) for n in (4, 7)}
                for n, frame in rows.items():
                    self.assertEqual([(o.verb, o.item, o.point) for o in frame.orders],
                                     [("build", "house", SITE)])
                    # Neither script could have seen a foundation when it chose.
                    self.assertFalse([u for u in (*before[n].own, *before[n].visible) if u.kind == "house"])
                    worker = next(u for u in before[n].own if u.id == frame.orders[0].actor)
                    self.assertAlmostEqual(abs(worker.pos[0]-SITE[0]), 4, delta=1)
                win = decided(game, numbers, (4, 7))
                lose = 11-win
                if not rotate:
                    # The default keeps the earlier order: the lower seat id settles first.
                    self.assertLess(numbers[win], numbers[lose])
                self.assertEqual(rows[win].view.stock[1], before[win].stock[1]-25)
                self.assertEqual(rows[lose].view.stock, before[lose].stock)
                # The public reason does not name the rival or the blocker.
                self.assertEqual(rows[lose].receipts[0].reason, "rejected")
                self.assertEqual(len(own(game, numbers[win], "house")), 1)
                self.assertEqual(own(game, numbers[lose], "house"), [])
                self.assertEqual([(c.owner, c.finished) for c in rows[lose].view.visible if c.kind == "house"],
                                 [(numbers[win], False)])

    def test_simultaneous_buyers_saw_one_price_but_only_one_could_pay_it(self):
        for moved, rotate in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(moved=moved, rotate=rotate):
                game, numbers = contested_market(moved, rotate=rotate)
                winner = decided(game, numbers, NUMBERS)
                if not rotate:
                    self.assertEqual(numbers[winner], 1)
                for n, p in numbers.items():
                    frame = game.frame(p)
                    self.assertEqual([(o.verb, o.item) for o in frame.orders], [("buy", "food")])
                    # Everybody held exactly the 100 gold quoted before the step.
                    self.assertEqual((frame.receipts[0].reason, frame.view.stock),
                                     ("", (300, 200, 0, 150)) if n == winner
                                     else ("resources", (200, 200, 100, 150)))

    def test_contested_site_winner_does_not_depend_on_seat_ids(self):
        winners = []
        for seed in SEEDS:
            first, second = (decided(*contested_site(moved, rotate=True, seed=seed)[:2], (4, 7))
                             for moved in (False, True))
            self.assertEqual(first, second)
            winners.append(first)
        self.assertEqual(set(winners), {4, 7})

    def test_simultaneous_market_orders_do_not_depend_on_seat_ids(self):
        winners = []
        for seed in SEEDS:
            first, second = (decided(*contested_market(moved, rotate=True, seed=seed), NUMBERS)
                             for moved in (False, True))
            self.assertEqual(first, second)
            winners.append(first)
        self.assertGreater(len(set(winners)), 1)

    def test_every_start_gets_first_turn_even_when_scans_match_the_player_count(self):
        """Four seats scan every four ticks, where a cyclic order would never change."""
        def ladder(moved):
            game, numbers = team_match(local("(defrule (true) => (buy-commodity food))"), moved=moved,
                                       book=rotating(market_book()), stock=(200, 200, 9000, 150))
            queue, gold = [], dict.fromkeys(numbers, 9000)
            rows = film(game, numbers, 96)
            for _, row in rows:
                # Each lot raises the shared price, so own spending reveals the settling order.
                paid = {n: gold[n]-row[n]["stock"][2] for n in numbers}
                gold = {n: row[n]["stock"][2] for n in numbers}
                self.assertEqual(len(set(paid.values())), 4)
                self.assertTrue(all(r[2] for n in numbers for r in row[n]["receipts"]))
                queue.append(tuple(sorted(numbers, key=paid.get)))
            return rows, queue
        rows, queue = ladder(False)
        self.assertEqual([tick for tick, _ in rows], list(range(4, 97, 4)))
        self.assertEqual({order[0] for order in queue}, set(NUMBERS))
        self.assertEqual({order[-1] for order in queue}, set(NUMBERS))
        self.assertEqual((rows, queue), ladder(True))


class ArrangementTests(TestCase):
    def world(self, seed=0, *, turned=False, stock=(200, 200, 100, 150), **options):
        grid = Grid.plain(40, 30)
        origins = {1: 1, 2: 0, 3: 2} if turned else {1: 0, 2: 1, 3: 2}
        w = World(grid, [Slot(k, stock=stock) for k in (1, 2, 3)], seed=seed, hz=2,
                  **{"order_origins": origins, **options})
        self.addCleanup(audit, w)
        workers = {k: w.spawn(k, "villager", pos) for k, pos in
                   ((1, (17.5, 12.5)), (2, (23.5, 12.5)), (3, (20.5, 16.5)))}
        return w, workers

    def test_shuffles_are_pinned_uniform_and_not_periodic(self):
        # Literal values protect recorded matches from a silent change of scheme.
        self.assertEqual([contention.arrangement(4, 5, t) for t in range(4)],
                         [(1, 0, 2, 3), (3, 0, 2, 1), (3, 1, 2, 0), (1, 3, 0, 2)])
        for count in (2, 3, 4, 8):
            for step in (1, count):
                rows = [contention.arrangement(count, seed, tick*step)
                        for seed in range(10) for tick in range(200)]
                self.assertTrue(all(sorted(r) == list(range(count)) for r in rows))
                for place in (0, count-1):
                    share = Counter(r[place] for r in rows)
                    for origin in range(count):
                        self.assertAlmostEqual(share[origin]/len(rows), 1/count, delta=.05)
        for args in ((0, 0, 0), (2, -1, 0), (2, 0, True), (2, 0, 1.0)):
            with self.assertRaises(ValueError):
                contention.arrangement(*args)

    def test_origins_name_the_same_ground_under_every_rotation(self):
        for terrain in ("open", "coast"):
            ground = {}
            for rotation in range(6):
                world, _ = setup(Match(teams=TEAMS, terrain=terrain, spacing=25, rotation=rotation),
                                 book=rotating())
                homes = {u.owner: u.pos for u in world.units.values() if u.kind == "town_center"}
                for seat, origin in world.order_origins.items():
                    self.assertEqual(ground.setdefault(origin, homes[seat]), homes[seat])
            self.assertEqual(len(set(ground.values())), 4)

    def test_receipts_return_by_seat_and_keep_each_seats_own_order(self):
        first = set()
        for seed in range(6):
            for turned in (False, True):
                w, workers = self.world(seed, turned=turned, stock=(0, 30, 0, 0))
                extra = {k: w.spawn(k, "villager", (x, 6.5)) for k, x in ((1, 5.5), (2, 33.5))}
                w._refresh()
                ranks = contention.ranks(w.order_origins, seed, 0)
                # Wood for one house. The first command in each tuple must get it.
                orders = {k: [Order(extra[k], "build", point=(x, 8), item="house"),
                              Order(workers[k], "build", point=(20, 12), item="house")]
                          for k, x in ((2, 32), (1, 6))}
                receipts = w.issue(orders)
                self.assertEqual(receipts, ((1, extra[1], ""), (1, workers[1], "resources"),
                                            (2, extra[2], ""), (2, workers[2], "resources")))
                settled = [e["owner"] for e in w.events if e["event"] in ("accepted", "rejected")]
                self.assertEqual(settled, sorted([1, 1, 2, 2], key=ranks.get))
                first.add(settled[0])
        self.assertEqual(first, {1, 2})

    def test_a_silent_or_busy_third_seat_cannot_change_a_tie(self):
        winners = set()
        for seed in range(6):
            results = []
            for busy in (False, True):
                w, workers = self.world(seed)
                orders = {k: [Order(workers[k], "build", point=(20, 12), item="house")] for k in (1, 2)}
                if busy:
                    orders[3] = [Order(workers[3], "move", point=(30, 20))]
                results.append([owner for owner, _, reason in w.issue(orders) if owner < 3 and not reason])
            self.assertEqual(len(results[0]), 1)
            self.assertEqual(*results)
            winners.update(results[0])
        self.assertEqual(winners, {1, 2})

    def test_retirement_still_waits_for_every_seat(self):
        first = set()
        for seed in range(6):
            w, workers = self.world(seed)
            blocker = w.spawn(1, "villager", (20.5, 12.5))
            receipts = w.issue({1: [Order(blocker, "retire")],
                                2: [Order(workers[2], "build", point=(20, 12), item="house")]})
            # The plot is still occupied for seat 2, even if seat 1 settled first.
            self.assertEqual(receipts, ((1, blocker, ""), (2, workers[2], "occupied")))
            self.assertNotIn(blocker, w.units)
            first.add(next(e["owner"] for e in w.events if e["event"] in ("accepted", "rejected")))
        self.assertEqual(first, {1, 2})

    def test_state_digest_names_the_switch_and_its_origins_without_using_rng(self):
        plain, _ = self.world(order_origins=None)
        on, workers = self.world()
        turned, _ = self.world(turned=True)
        self.assertEqual(len({w.checksum() for w in (plain, on, turned)}), 3)
        self.assertEqual(on.checksum(), self.world()[0].checksum())
        on.order_origins = turned.order_origins = None
        self.assertEqual({w.checksum() for w in (on, turned)}, {plain.checksum()})
        on, workers = self.world()
        on.step({k: [Order(workers[k], "build", point=(20, 12), item="house")] for k in (1, 2)})
        self.assertEqual(on.streams, {})
        for bad in ({}, {1: 0, 2: 1}, {True: 0, 2: 1, 3: 2}, {1.0: 0, 2: 1, 3: 2},
                    {1: 0, 2: 1, 3: 1}, {1: 1, 2: 2, 3: 3}, {1: 0, 2: True, 3: 2}, (0, 1, 2)):
            with self.assertRaisesRegex(ValueError, "order origins"):
                self.world(order_origins=bad)

    def test_switch_is_strict_optional_and_survives_replay_and_restart(self):
        for value in (1, 0, None, "true"):
            with self.assertRaisesRegex(ValueError, "rotate_orders"):
                setup(Match(), book=openings() | {"rotate_orders": value})
        off = openings() | {"rotate_orders": False}
        self.assertEqual(setup(Match(), book=off)[0].checksum(), setup(Match())[0].checksum())

        package = local("(defrule (true) => (buy-commodity food))", COUNTER)

        def start(rotate, **options):
            book = market_book() | ({"rotate_orders": True} if rotate else {})
            return team_match(package, book=book, stock=(200, 200, 9000, 150), cadence=CADENCE, **options)[0]
        root = start(True)
        straight = root.fork()
        straight.run(31)
        game = root.fork()
        game.run(14)
        raw, branch = host_restart.dumps(game), game.fork()
        restored = host_restart.loads(root, raw)
        for copy in (game, branch, restored):
            copy.run(31)
            self.assertEqual(copy.report(), straight.report())
        self.assertEqual(Session.loads(game._game.dumps()).checksum, game._game.checksum)
        for other in (start(False), start(True, seed=6), start(True, moved=True)):
            with self.assertRaisesRegex(ReplayError, "does not match"):
                host_restart.loads(other, raw)
        legacy = start(False)
        legacy.run(31)
        self.assertNotEqual([legacy.observe(p).stock for p in range(1, 5)],
                            [straight.observe(p).stock for p in range(1, 5)])


class TwoHumansTests(TestCase):
    numbers = {6: 1, 3: 2, 8: 3}

    def start(self, **options):
        """Allied people on seats 1 and 2, one script on seat 3, called player 8."""
        package = local("""
(defrule (true) => (set-goal 1 0) (set-goal 2 0) (set-goal 3 0) (set-goal 4 0)
  (up-get-fact players-in-game enemy 5) (up-get-fact players-in-game ally 6))
(defrule (players-stance any-human-enemy enemy) => (set-goal 1 1))
(defrule (player-human player-6) (player-human player-3) => (set-goal 2 1))
(defrule (player-human player-8) => (set-goal 3 1))
(defrule (player-computer any-enemy) => (set-goal 4 1))
(defrule (true) => (up-full-reset-search) (set-strategic-number sn-focus-player-number 6)
  (up-find-remote c: 448 c: 5) (up-get-search-state 10))
(defrule (up-compare-goal 12 c:> 0) => (train villager) (disable-self))
#load-if-defined UP-HUMAN-ALLY
(defrule (true) => (unsupported-branch))
#end-if
""")
        return ScriptMatch(Match(teams=(3, 3, None), spacing=25), {3: package}, humans=(1, 2),
                           numbers=self.numbers, schedule=Schedule(every=3), **options)

    def play(self, game, until, plans=None):
        """Manual input uses each person's own handles and is sent exactly once."""
        plans = dict(plans or {})
        while game.turn.tick < until and not game.done:
            game.step({k: plans.pop((k, game.turn.tick), []) for k in game.required})
        return game

    def script_side(self, game):
        return (asdict(game.frame(3)), game.report()["scripts"]["3"]["machine_digest"])

    def test_hidden_human_play_reaches_the_script_only_by_sight(self):
        root = self.start()
        self.assertEqual(root.required, (1, 2))
        centre = own(root, 1, "town_center")[0].id
        riders = {k: own(root, k, "scout")[0].id for k in (1, 2)}
        home = own(root, 3, "town_center")[0].pos
        quiet = self.play(root.fork(), 6)
        self.assertEqual(referee_goals(quiet, 3, 1, 2, 3, 4, 5, 6), (1, 1, 0, 0, 2, 0))

        # A real, paid and partly refused order in fog must not change the script.
        busy = root.fork()
        busy.step({1: [Order(centre, "train", item="villager")],
                   2: [Order(own(root, 2, "town_center")[0].id, "train", item="knight")]})
        self.assertEqual([r.accepted for k in (1, 2) for r in busy.frame(k).receipts], [True, False])
        self.assertEqual([busy.observe(k).stock[0] for k in (1, 2)], [150, 200])
        self.play(busy, 6)
        self.assertNotEqual(busy.report()["session_digest"], quiet.report()["session_digest"])
        self.assertEqual(self.script_side(busy), self.script_side(quiet))

        for seat, reacts in ((1, True), (2, False)):
            with self.subTest(visitor=seat):
                game = root.fork()
                control = root.fork()
                order = {(seat, 0): [Order(riders[seat], "move", point=(home[0], home[1]+4))]}
                met = None
                while game.turn.tick < 45:
                    sighted = [c.owner for c in game.observe(3).visible]
                    if met is None and not sighted:
                        self.assertEqual(self.script_side(game), self.script_side(control))
                    elif met is None:
                        met = game.turn.tick
                        self.assertEqual(sighted, [seat])
                    self.play(game, game.turn.tick+3, order)
                    order = {}
                    self.play(control, game.turn.tick)
                self.assertIsNotNone(met)
                self.assertGreater(met, 6)
                row = game.report()["scripts"]["3"]
                # Player 6 is seat 1. A visit by player 3 is seen but is not the focus.
                self.assertEqual(row["accepted"], {"train/villager": 1} if reacts else {})
                self.assertEqual(game.observe(3).stock[0], 150 if reacts else 200)
                self.assertEqual(control.report()["scripts"]["3"]["accepted"], {})
                self.assertEqual(control.observe(3).stock[0], 200)

    def test_two_people_and_the_script_commit_on_one_tick(self):
        game = self.start()
        snapshot = game.report()
        scout = own(game, 1, "scout")[0]
        # Seat 2 cannot command seat 1's unit even as an ally. Nothing is committed.
        with self.assertRaisesRegex(ValueError, "not in this seat's view"):
            game.step({1: [Order(scout.id, "move", point=(30, 30))], 2: [Order(scout.id, "idle")]})
        self.assertEqual(game.report(), snapshot)
        trains = {k: [Order(own(game, k, "town_center")[0].id, "train", item="villager")] for k in (1, 2)}
        game.step(trains)
        self.assertEqual(game.turn.tick, 3)
        for k in (1, 2):
            self.assertEqual([(r.actor, r.accepted) for r in game.frame(k).receipts],
                             [(trains[k][0].actor, True)])
            self.assertEqual(game.observe(k).stock[0], 150)
        self.assertEqual(game.scan_summary(3)["tick"], 0)
        # The script's own frame carries no trace of either person's commands.
        self.assertEqual((game.frame(3).orders, game.frame(3).receipts), ((), ()))


class BranchTests(TestCase):
    schedules = {1: Schedule(every=2), 3: Schedule(every=5), 4: Schedule(every=3)}

    def start(self, *, numbers=NUMBERS, schedules=None):
        return ScriptMatch(Match(teams=TEAMS, spacing=25), dict.fromkeys((1, 3, 4), patrol()),
                           humans=(2,), numbers=numbers, seed=5, schedules=schedules or self.schedules)

    def play(self, game, until, orders=()):
        while game.turn.tick < until:
            game.step({2: list(orders)}, ticks=min(game.interval, until-game.turn.tick))
            orders = ()
        return game

    def test_fork_and_restart_between_unaligned_scans(self):
        root = self.start()
        scout = own(root, 2, "scout")[0].id
        march = [Order(scout, "move", point=CENTRE)]
        straight = self.play(self.play(root.fork(), 7, march), 37)

        game = self.play(root.fork(), 7, march)
        # Scans at 2, 3 and 5 ticks: seat 1 is due at 8, seat 4 at 9, seat 3 at 10.
        self.assertEqual([game.scan_summary(p)["tick"] for p in (1, 3, 4)], [6, 5, 6])
        raw, pinned = host_restart.dumps(game), game.report()
        branch = game.fork()
        self.play(branch, 37, [Order(scout, "idle")])
        self.assertEqual(game.report(), pinned)
        self.assertEqual(host_restart.dumps(game), raw)

        restored = host_restart.loads(root, raw)
        self.assertIsNot(restored, game)
        self.assertEqual(restored.report(), pinned)
        for copy in (game, restored):
            self.assertEqual(self.play(copy, 37).report(), straight.report())
        # The recalled scout changed what the enemies met, hence their commands.
        live, other = straight.report()["scripts"], branch.report()["scripts"]
        self.assertGreater(live["1"]["accepted"]["attack"], 0)
        self.assertNotEqual(live["1"]["machine_digest"], other["1"]["machine_digest"])
        self.assertEqual([live[k]["scans"] for k in "134"], [other[k]["scans"] for k in "134"])
        self.assertEqual([referee_goals(branch, p, 90)[0] for p in (1, 3, 4)], [19, 8, 13])

    def test_restart_rejects_another_lobby_or_swapped_memories(self):
        root = self.start()
        raw = host_restart.dumps(self.play(root.fork(), 7))
        renumbered = NUMBERS | {4: 3, 2: 1}
        rescheduled = {1: self.schedules[4], 3: self.schedules[3], 4: self.schedules[1]}
        for other in (self.start(numbers=renumbered), self.start(schedules=rescheduled)):
            with self.assertRaisesRegex(ReplayError, "does not match"):
                host_restart.loads(other, raw)
        body = json.loads(raw)["payload"]
        machines = body["machines"]
        self.assertEqual(len(set(machines.values())), 3)
        body["machines"] = machines | {"1": machines["4"], "4": machines["1"]}
        with self.assertRaisesRegex(ReplayError, "diverged"):
            host_restart.loads(root, codec.document(body, Limits()))
        self.assertEqual(root.turn.tick, 0)
