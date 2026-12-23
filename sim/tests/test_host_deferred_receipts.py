"""Purchases that the World refuses after the script has already reserved them.

Refusals here are never injected. A hidden unit covers a site, another seat
claims the tile first, or an earlier trade in the same batch moves the price.
Every receipt comes from World.issue and is passed back unchanged.
"""
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.tests.test_host_vm import script


READ = """
(defrule (true) => (up-get-fact escrow-amount wood 60) (up-get-fact wood-amount 0 61)
  (up-get-fact escrow-amount food 62) (up-get-fact escrow-amount gold 63))
"""
SITES = """
(defrule (true) => (set-goal 51 with-escrow) (set-goal 43 14) (set-goal 44 18)
  (set-goal 45 14) (set-goal 46 26) (set-strategic-number sn-placement-zone-size 0))
"""
APPROACH = "manager:approach-building"
ZONE = "placement:managed-zone"


class Table:
    """One World and the scripted seats that act in it."""

    def __init__(self, size, slots, units, scripts, *, systems=None, starts, loose=False):
        grid = Grid.plain(*size)
        self.w = w = World(grid, slots, hz=2, systems=systems, limit_s=300)
        self.ids = [w.spawn(*u) for u in units]
        teams = {s.id: s.side for s in slots} if slots[0].side >= 0 else None
        self.ai = {k: HostController(script(src), Seat(k, grid.rows, starts, cap=40, teams=teams),
                                     rules=w.rules, allow_approximate=loose)
                   for k, src in scripts.items()}
        self.log = []

    def step(self, others=None):
        w, tick = self.w, self.w.tick
        batch = {k: ai(w.observe(k)) for k, ai in self.ai.items()}
        rows = w.issue({**batch, **(others or {})})
        for k, ai in self.ai.items():
            mine = [r for r in rows if r[0] == k]
            ai.acknowledge(tick, mine)
            self.log += [(tick, k, o, r[2]) for o, r in zip(batch[k], mine, strict=True)]
        w.step()
        audit(w)

    def until(self, test, limit=300):
        while not test():
            if self.w.tick >= limit:
                raise AssertionError(f"condition not reached by tick {limit}")
            self.step()

    def sent(self, *verbs, seat=1):
        return [(t, o, why) for t, k, o, why in self.log if k == seat and o.verb in verbs]

    def refused(self, seat=1):
        return [(t, o, why) for t, k, o, why in self.log if k == seat and why]

    def own(self, kind, seat=1):
        return [u for u in self.w.observe(seat).own if u.kind == kind]

    def stock(self, seat=1):
        return tuple(self.w.players[seat].stock)

    def spent(self, seat=1):
        return tuple(self.w.players[seat].totals.get("spent", (0,)*4))

    def books(self, seat=1):
        memory = self.ai[seat].state.memory
        return tuple(memory["remaining"]), tuple(memory["escrow"])


def crossing(body, *, blocked, stock, units=(), loose=True):
    """Two builders with equal walks. The first site may hide an enemy in one corner."""
    base = [(1, "town_center", (8, 10)), (2, "town_center", (36, 24)),
            (1, "barracks", (3.5, 14.5)), (1, "villager", (5.5, 18.5)), (1, "villager", (5.5, 26.5))]
    if blocked:
        base.append((2, "spearman", (15.4, 19.4)))
    return Table((44, 32), [Slot(1, age=2, stock=stock, cap=40), Slot(2, age=2, cap=40)],
                 [*base, *units], {1: body}, starts={1: (8, 10), 2: (36, 24)}, loose=loose)


def bazaar(body, stock, *, mine=False):
    """Two markets. The second equal purchase in a batch costs more than its quote."""
    units = [(1, "town_center", (8, 10)), (2, "town_center", (36, 24)), (3, "town_center", (8, 26)),
             (1, "barracks", (3.5, 15.5)), (1, "range", (14.5, 14.5)), (1, "smith", (14.5, 5.5)),
             (1, "market", (20, 10)), (1, "market", (20, 16))]
    if mine:
        units += [(1, "villager", (11.5, 9.5)), (1, "villager", (11.5, 10.5))]
    t = Table((44, 32), [Slot(1, 1, age=2, stock=stock, cap=40), Slot(2, 2, age=2, cap=40),
                         Slot(3, 1, age=2, cap=40)], units, {1: body},
              systems={"exchange": {}, "relations": {}, "aid": {}},
              starts={1: (8, 10), 2: (36, 24), 3: (8, 26)})
    if mine:
        t.w.resource("gold", (11.5, 7.5), 500)
    return t


BUY_TWICE = "(up-buy-commodity c: wood c: 100) (up-buy-commodity c: wood c: 100)"


class DeferredReceiptTests(TestCase):
    def test_holds_cannot_erase_a_later_reserve_change_or_payment(self):
        # At issue time 175 wood is held for the walk. No receipt has paid it.
        for middle, left, kept in (("", 225, 225), ("(up-train 51 c: spearman)", 200, 200),
                                   ("(up-modify-escrow wood c:- 25)", 225, 200),
                                   ("(release-escrow wood)", 225, 0), ("(up-release-escrow)", 225, 0)):
            for blocked in (True, False):
                with self.subTest(action=middle, blocked=blocked):
                    body = SITES + """
(defrule (true) => (up-modify-escrow wood c:= 225)
  (up-set-target-point 43) (up-build place-point 51 c: archery-range)
  """ + middle + """ (disable-self))""" + READ
                    t = crossing(body, blocked=blocked, stock=(200, 225, 0, 0))
                    t.step()
                    self.assertEqual(len(t.sent("move")), 1)
                    self.assertFalse(t.sent("build"))
                    self.assertEqual((t.books()[0][1], t.books()[1][1]), (left, kept))
                    self.assertLessEqual(t.ai[1].goals[61], left-175)
                    t.until(lambda: t.sent("build"))
                    self.assertEqual([why for _, _, why in t.sent("build")], ["occupied" if blocked else ""])
                    final = left if blocked else left-175
                    self.assertEqual((t.books()[0][1], t.books()[1][1]), (final, min(kept, final)))
                    t.step()
                    self.assertEqual((t.ai[1].goals[60], t.ai[1].goals[61]),
                                     (min(kept, final), max(final-kept, 0)))
                    self.assertEqual(t.stock()[1], final)

    def test_builder_reassigned_while_escrow_is_in_use(self):
        body = SITES + """
(defrule (true) => (up-modify-escrow wood c:= 225)
  (up-set-target-point 43) (up-build place-point 51 c: archery-range)
  (up-train 51 c: spearman) (disable-self))""" + READ
        t = crossing(body, blocked=False, stock=(200, 225, 0, 0))
        t.step()
        _, move, _ = t.sent("move")[0]
        self.assertEqual(t.w.issue({1: [Order(move.actor, "move", point=(9.5, 14.5))]}),
                         ((1, move.actor, ""),))
        t.w.step()
        t.step()
        self.assertNotIn("approaches", t.ai[1].state.memory)
        self.assertFalse(t.sent("build"))
        self.assertEqual((t.ai[1].goals[60], t.ai[1].goals[61], t.stock()[1]), (200, 0, 200))

    def test_two_arrivals_in_one_batch_settle_separately_and_the_refused_one_can_retry(self):
        # Unescrowed spearmen compete for the wood on every scan.
        body = SITES + """
(defrule (true) => (up-modify-escrow wood c:= 350)
  (up-set-target-point 43) (up-build place-point 51 c: archery-range)
  (up-set-target-point 45) (up-build place-point 51 c: stable) (disable-self))
(defrule (game-time >= 12) (up-object-type-count-total c: archery-range == 0) =>
  (up-set-target-point 43) (up-build place-point 51 c: archery-range) (disable-self))
""" + READ + "(defrule (can-train spearman) => (train spearman))"
        for blocked in (True, False):
            with self.subTest(blocked=blocked):
                t = crossing(body, blocked=blocked, stock=(200, 350, 0, 0))
                ai = t.ai[1]
                while not t.sent("build"):
                    # On the way the money is held, but neither spent nor unreserved.
                    self.assertEqual((t.stock()[1], t.spent()), (350, (0,)*4))
                    self.assertFalse(t.own("range") or t.own("stable"))
                    if t.w.tick:
                        self.assertEqual((ai.goals[60], ai.goals[61]), (350, 0))
                        self.assertEqual(t.books(), ((200, 350, 0, 0), (0, 350, 0, 0)))
                    t.step()
                arrival = t.sent("build")
                self.assertEqual(len(t.sent("move")), 2)
                self.assertGreater(arrival[0][0], 0)
                self.assertEqual({tick for tick, *_ in arrival}, {t.w.tick-1})
                self.assertEqual([(o.item, why) for _, o, why in arrival],
                                 [("range", "occupied" if blocked else ""), ("stable", "")])
                kept = 175 if blocked else 0
                self.assertEqual(t.books(), ((200, kept, 0, 0), (0, kept, 0, 0)))
                self.assertEqual((t.stock()[1], t.spent()[1]), (kept, 350-kept))
                self.assertEqual((len(t.own("range")), len(t.own("stable"))), (int(not blocked), 1))
                for _ in range(4):
                    t.step()
                    self.assertEqual((ai.goals[60], ai.goals[61]), (kept, 0))
                if blocked:
                    foe = t.ids[-1]
                    self.assertFalse(t.own("range"))
                    t.step({2: [Order(foe, "move", point=(24.5, 19.5))]})
                t.until(lambda: t.own("range") and all(u.finished for k in ("range", "stable")
                                                       for u in t.own(k)))
                # One payment per building, and never for the waiting spearman.
                self.assertEqual(t.spent(), (0, 350, 0, 0))
                self.assertEqual(t.stock()[1], 0)
                self.assertEqual(len(t.sent("build")), 2+blocked)
                self.assertEqual(len(t.refused()), int(blocked))
                self.assertFalse(t.sent("train"))
                self.assertEqual(ai.state.approximations, {APPROACH, ZONE})

    def test_only_deliveries_enter_a_percentage_across_the_walk_and_the_refusal(self):
        body = """
(defrule (true) => (set-escrow-percentage wood 50) (set-goal 43 30) (set-goal 44 14) (disable-self))
(defrule (game-time >= 12) =>
  (up-build-line 43 43 c: archery-range) (disable-self))""" + READ
        for blocked in (True, False):
            with self.subTest(blocked=blocked):
                units = [(1, "villager", (4.5, 9.5)), (1, "villager", (4.5, 11.5))]
                if blocked:
                    units.append((2, "spearman", (31.4, 15.4)))
                t = crossing(body, blocked=False, stock=(0, 175, 0, 0), units=units)
                ai, w = t.ai[1], t.w
                tree = w.resource("wood", (3.5, 10.5), 500)
                gatherers = [u.id for u in t.own("villager") if u.pos[0] == 4.5]
                # Separate labor. The script under test only builds.
                rows = w.issue({1: [Order(uid, "gather", tree) for uid in gatherers]})
                self.assertFalse(any(r[2] for r in rows))
                t.until(lambda: t.sent("build"))
                before = w.players[1].totals["delivered"][1]
                (left, *_), = t.sent("move")
                arrived = t.w.tick-1
                self.assertTrue([e for e in w.events if e["event"] == "delivery"
                                 and left < e["tick"] < arrived])
                (_, order, why), = t.sent("build")
                self.assertEqual((order.item, why), ("range", "occupied" if blocked else ""))
                t.until(lambda: w.players[1].totals["delivered"][1] > before)
                t.step()
                loads = [e["amount"] for e in w.events if e["event"] == "delivery"]
                saved = sum(n//2 for n in loads)
                kept = 175 if blocked else 0
                self.assertEqual(t.stock()[1], kept+sum(loads))
                self.assertEqual((ai.goals[60], ai.goals[61]), (saved, t.stock()[1]-saved))
                self.assertEqual(t.spent()[1], 175-kept)

    def test_two_seats_arrive_together_and_only_the_loser_keeps_its_money(self):
        body = """
(defrule (true) => (set-goal 51 with-escrow) (set-goal 43 22) (set-goal 44 16)
  (set-goal 45 22) (set-goal 46 21) (set-goal 70 0))
(defrule (up-object-type-count-total c: house == 0) (up-can-build-line 51 43 c: house)
  => (up-build-line 43 43 c: house) (set-goal 70 1))
(defrule (goal 70 0) (up-object-type-count-total c: house == 0) (up-can-build-line 51 45 c: house)
  => (up-build-line 45 45 c: house))""" + READ
        # Mirrored about the center of the first site.
        t = Table((44, 32), [Slot(k, age=2, stock=(0, 25, 0, 0), cap=40) for k in (1, 2)],
                  [(1, "town_center", (8, 16)), (2, "town_center", (36, 16)),
                   (1, "villager", (14.5, 16.5)), (2, "villager", (29.5, 16.5))],
                  {1: body, 2: body}, starts={1: (8, 16), 2: (36, 16)}, loose=True)
        t.until(lambda: t.sent("build") or t.sent("build", seat=2))
        first, other = t.sent("build")[0], t.sent("build", seat=2)[0]
        self.assertGreater(first[0], 0)
        self.assertEqual((first[0], first[1].point), (other[0], other[1].point))
        self.assertEqual((first[2], other[2]), ("", "occupied"))
        self.assertFalse(t.w.observe(1).visible)
        self.assertEqual([t.stock(k)[1] for k in (1, 2)], [0, 25])
        self.assertEqual([t.books(k)[0][1] for k in (1, 2)], [0, 25])
        # The loser must discover the foundation before it can choose another site.
        t.until(lambda: all(any(u.finished for u in t.own("house", k)) for k in (1, 2)))
        self.assertEqual([t.own("house", k)[0].pos for k in (1, 2)], [first[1].point, (22, 21)])
        self.assertEqual([t.spent(k) for k in (1, 2)], [(0, 25, 0, 0)]*2)
        self.assertFalse(t.refused(1))
        self.assertEqual({why for *_, why in t.refused(2)}, {"occupied"})

    def test_price_drift_refuses_research_or_production_after_accepted_trades(self):
        # The reserve pays for one item. A villager competes for the same food.
        cases = (("research", "fletching", "(up-can-research 51 c: ri-fletching)",
                  "(up-research 51 c: ri-fletching)", (100, 0, 50, 0)),
                 ("train", "archer", "(up-object-type-count-total c: archer == 0) (up-can-train 51 c: archer)",
                  "(up-train 51 c: archer)", (0, 25, 45, 0)))
        for verb, item, fact, action, cost in cases:
            for spare in (0, 3):
                with self.subTest(item=item, spare=spare):
                    body = f"""
(defrule (true) => (set-goal 51 with-escrow)
  (up-full-reset-search) (up-find-local c: villager c: 2)
  (up-filter-status c: status-resource c: list-active) (up-find-resource c: gold c: 1)
  (up-target-objects 0 action-default -1 -1) (disable-self))
(defrule (true) => (up-modify-escrow food c:= {cost[0]}) (up-modify-escrow wood c:= {cost[1]})
  (up-modify-escrow gold c:= {cost[2]}) {BUY_TWICE} (disable-self))
(defrule {fact} => {action})
""" + READ + "(defrule (can-train villager) => (train villager))"
                    t = bazaar(body, (cost[0], cost[1], 200+cost[2]+spare, 0), mine=True)
                    ai = t.ai[1]
                    t.step()
                    self.assertEqual([why for *_, why in t.sent("buy")], ["", ""])
                    (_, order, why), = t.sent(verb)
                    self.assertEqual((order.item, why), (item, "" if spare else "resources"))
                    paid = [e["gold"] for e in t.w.events if e["event"] == "market_buy"]
                    self.assertEqual(paid, [100, 103])
                    if spare:
                        self.assertEqual(t.spent(), cost)
                        self.assertEqual(t.stock(), (0, 200, 0, 0))
                        continue
                    self.assertEqual(t.spent(), (0,)*4)
                    self.assertEqual(t.stock(), (cost[0], cost[1]+200, cost[2]-3, 0))
                    self.assertEqual(t.books()[1], cost)
                    t.step()
                    # The next view replaces the quote with the gold really left.
                    self.assertEqual([ai.goals[i] for i in (62, 60, 63)], [cost[0], cost[1], cost[2]-3])
                    t.until(lambda: len(t.sent(verb)) == 2)
                    retry, _, why = t.sent(verb)[1]
                    self.assertEqual(why, "")
                    self.assertGreater(t.w.players[1].totals["delivered"][2], 0)
                    done = (lambda: "fletching" in t.w.players[1].techs) if verb == "research" else (
                        lambda: t.own("archer"))
                    self.assertFalse(done())
                    t.until(done)
                    self.assertEqual(t.spent(), cost)
                    self.assertEqual(len(t.refused()), 1)
                    self.assertFalse([o for _, o, _ in t.sent("train") if o.item == "villager"])
                    self.assertEqual(ai.state.approximations, set())

    def test_equal_tributes_from_one_market_keep_their_own_receipts(self):
        # A false gold receipt would stop this strict script on its next scan.
        body = f"""
(defrule (true) => (set-escrow-percentage gold 100) {BUY_TWICE}
  (tribute-to-player 3 food 10) (tribute-to-player 3 gold 3) (tribute-to-player 3 gold 3)
  (tribute-to-player 3 food 20) (disable-self))""" + READ
        t = bazaar(body, (100, 0, 208, 0))
        t.step()
        sent = t.sent("tribute")
        self.assertEqual(sent[1][1], sent[2][1])
        self.assertEqual([(o.item, o.amount, why) for _, o, why in sent],
                         [("food", 10, ""), ("gold", 3, ""), ("gold", 3, "resources"), ("food", 20, "")])
        # 30 percent tax: 13 + 26 food and one gold payment of 4.
        self.assertEqual(t.stock(), (61, 200, 1, 0))
        self.assertEqual(t.books()[0], (61, 0, 4, 0))
        self.assertEqual(dict(t.w.observe(3).relations.received), {1: (30, 0, 3, 0)})
        for _ in range(3):
            t.step()
        self.assertEqual(t.books(), ((61, 200, 1, 0), (0,)*4))
        self.assertEqual(t.ai[1].state.approximations, set())
        self.assertEqual(len(t.log), 6)
