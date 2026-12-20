"""Market, tribute and trade routes on a real World, driven tick by tick.

The controller is not assumed to know about sim.exchange. ``Harness`` routes
the exchange verbs, calls plan/cancel/on_death, and otherwise repeats the
World.step pipeline with the real combat.travel/combat.move collision model.
"""
from copy import deepcopy
import json
from pathlib import Path
from random import Random
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim import combat, economy
from sim.exchange import Exchange, GOODS, Quote, VERBS, normalize
from sim.rules import RESOURCES

REFERENCE = Path(__file__).resolve().parents[1] / "reference.json"
RICH = (5000, 5000, 5000, 5000)


def make_rules(market="market", cart="trade_cart", dock="dock", ship="trade_ship"):
    data = json.loads(REFERENCE.read_text(encoding="utf8"))
    data["label"] = "exchange-test"
    types = data["types"]
    types[market] = types.pop("market")
    types[dock] = types.pop("dock") if dock != "dock" else types["dock"]
    for row in types.values():
        if row.get("producer") == "dock":
            row["producer"] = dock
    types[cart] = dict(hp=70, speed=1.0, sight=7, radius=.3, group="trade", age=2,
                       producer=market, cost=[0, 100, 50, 0], seconds=50)
    types[ship] = dict(hp=200, speed=1.6, sight=8, radius=.5, medium="water", group="ship",
                       age=2, producer=dock, cost=[0, 100, 50, 0], seconds=35)
    return Rules.from_dict(data)


RULES = make_rules()


class Harness:
    """Plays the role of the main controller for an attached Exchange."""

    def __init__(self, w, ex):
        self.w, self.ex = w, ex

    def order(self, owner, o):
        w = self.w
        w._refresh()
        u = w.units.get(o.actor)
        if o.verb in VERBS:
            if not u or u.owner != owner:
                return "unavailable"
            return self.ex.command(w, u, o)
        before = u.order if u else None
        reason = w.issue({owner: [o]})[0][2]
        if u and before.verb == "trade" and u.order != before:
            self.ex.cancel(w, u)
        return reason

    def step(self):
        w, ex = self.w, self.ex
        w._refresh()
        w.tick += 1
        for p in w.players.values():
            p.work_seen.clear()
        moves, committed = {}, []
        for u in list(w.units.values()):
            if u.inside or u.builders_needed or w.players[u.owner].defeated:
                continue
            if u.order.verb in ("gather", "finish", "board"):
                economy.plan(w, u, moves)
            elif u.order.verb == "trade":
                ex.plan(w, u, moves)
            elif u.order.verb != "idle":
                combat.plan(w, u, moves, committed)
        combat.move(w, moves)
        combat.release(w, committed)
        alive = dict(w.units)
        combat.resolve(w)
        for uid, u in alive.items():
            if uid not in w.units:
                ex.on_death(w, u)
        economy.produce(w)
        w._dirty = True
        w._finish()

    def run(self, seconds):
        for _ in range(round(seconds * self.w.hz)):
            self.step()

    def until(self, predicate, limit_s=400):
        for _ in range(round(limit_s * self.w.hz)):
            if predicate():
                return self.w.tick
            self.step()
        raise AssertionError("condition not reached")

    def kill(self, uid):
        u = self.w.units[uid]
        self.w.kill(u, 0)
        self.ex.on_death(self.w, u)

    def handle(self, owner, uid):
        return self.w.contact_id(owner, uid)

    def audit(self):
        w = self.w
        for k, p in w.players.items():
            for i in range(len(RESOURCES)):
                def get(name):
                    return p.totals.get(name, (0, 0, 0, 0))[i]
                expect = (p.slot.stock[i] + get("delivered") + get("refund") - get("spent")
                          + get("trade_in") - get("trade_out"))
                if p.stock[i] < 0 or p.stock[i] != expect:
                    raise AssertionError(f"unbalanced {RESOURCES[i]} for {k}")
                for name in ("trade_in", "trade_out"):
                    if get(name) < 0:
                        raise AssertionError("ledger vectors must be positive")
        self.ex.check(w)
        json.dumps(self.ex.state())

    def frozen(self):
        return self.w.checksum(), json.dumps(self.ex.state(), sort_keys=True)


class PartnerWorld(World):
    """A World with an explicit trade agreement table, separate from alliances."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.deals = set()

    def partner(self, a, b):
        return frozenset((a, b)) in self.deals


def world(slots=None, width=64, rules=RULES, kind=World, **config):
    slots = slots or [Slot(1, team=1, stock=RICH, age=2), Slot(2, team=1, stock=RICH, age=2),
                      Slot(3, team=2, stock=RICH, age=2)]
    w = kind(Grid.plain(width, 24, water_y=16), slots, rules=rules, limit_s=5000)
    return Harness(w, Exchange(config))


class Base(unittest.TestCase):
    def tearDown(self):
        for h in getattr(self, "audited", ()):
            h.audit()

    def setup_land(self, kind=World, **config):
        """Player 1 trades with ally 2. Player 3 is the opponent."""
        h = world(kind=kind, **config)
        self.audited = [h]
        w = h.w
        self.home = w.spawn(1, "market", (6, 6))
        self.ally = w.spawn(2, "market", (50, 6))
        self.enemy = w.spawn(3, "market", (20, 13))
        self.cart = w.spawn(1, "trade_cart", (9, 6))
        self.scout = w.spawn(1, "scout", (44.5, 6.5))
        self.handle = h.handle(1, self.ally)
        self.assertIsNotNone(self.handle)
        return h

    def value(self, h, a, b, ship=False):
        ua, ub = h.w.units[a], h.w.units[b]
        from math import hypot
        return h.ex.route_value(hypot(ua.x - ub.x, ua.y - ub.y), ship)


class ConfigTests(unittest.TestCase):
    def test_defaults_names_and_invalid_values(self):
        c = normalize({"market": "bazaar", "trade_cart": "caravan", "prices": {"food": 90}})
        self.assertEqual((c["market"], c["trade_cart"], c["prices"]["food"], c["prices"]["wood"]),
                         ("bazaar", "caravan", 90, 100))
        self.assertEqual(c["tribute_lot"], c["lot"])
        self.assertEqual(normalize(None), normalize({"schema": "sim.exchange.v1"}))
        json.dumps(c)
        source = {"prices": {"food": 50}}
        Exchange(source).prices["food"] = 1
        self.assertEqual(source, {"prices": {"food": 50}})
        for bad in ({"unknown": 1}, {"schema": "x"}, {"lot": 0}, {"lot": 1.5},
                    {"prices": {"gold": 100}}, {"prices": {"food": 5}}, {"price_min": 50, "price_max": 40},
                    {"price_step": 0}, {"sell_fee": 0}, {"sell_fee": 100}, {"tribute_tax": 100},
                    {"price_min": 1, "sell_fee": 50, "prices": {"food": 20, "wood": 20, "stone": 20}},
                    {"route_linear": -1}, {"route_quadratic": float("nan")}, {"own_routes": 1},
                    {"market": ""}, {"market": None}, {"trade_cart": "market"}, []):
            self.assertRaises(ValueError, Exchange, bad)
        Exchange({"trade_ship": None, "dock": None})

    def test_quotes_are_stable_read_only_tuples(self):
        ex = Exchange({"price_step": 5, "sell_fee": 20})
        q = ex.quotes()
        self.assertIsInstance(q, tuple)
        self.assertEqual(q, ex.quotes())
        self.assertEqual([x.item for x in q], list(GOODS))
        self.assertEqual(q[0], Quote("food", 100, 100, 76))
        with self.assertRaises(AttributeError):
            q[0].buy = 1
        self.assertEqual(json.loads(json.dumps(q))[2], ["stone", 100, 130, 100])

    def test_route_value_formula(self):
        ex = Exchange({"route_linear": .5, "route_quadratic": .02, "route_cap": 60,
                       "route_min_distance": 12, "ship_percent": 150})
        self.assertEqual(ex.route_value(11.9), 0)
        self.assertEqual(ex.route_value(20), 18)
        self.assertEqual(ex.route_value(20, ship=True), 27)
        self.assertEqual(ex.route_value(100), 60)


class MarketTests(Base):
    def setUp(self):
        self.h = self.setup_land(price_min=20, price_max=40, price_step=7, sell_fee=10,
                                 prices={"food": 30, "wood": 25, "stone": 40})
        self.p = self.h.w.players[1]

    def test_prices_move_with_trades_within_bounds(self):
        h, p = self.h, self.p
        self.assertEqual(h.order(1, Order(self.home, "buy", item="food")), "")
        self.assertEqual(p.stock[0], 5100)
        self.assertEqual(p.stock[2], 4970)
        self.assertEqual(h.ex.prices["food"], 37)
        h.order(1, Order(self.home, "buy", item="food"))
        h.order(1, Order(self.home, "buy", item="food"))
        self.assertEqual(h.ex.prices["food"], 40)
        self.assertEqual(p.stock[2], 4970 - 37 - 40)
        for _ in range(5):
            self.assertEqual(h.order(1, Order(self.home, "sell", item="wood")), "")
        self.assertEqual(h.ex.prices["wood"], 20)
        # 25 -> 20 (pays 18), then floor stays at 20 (pays 18 each)
        self.assertEqual(p.stock[2], 4970 - 77 + 18 * 5)
        self.assertEqual(p.totals["trade_in"], [300, 0, 90, 0])
        self.assertEqual(p.totals["trade_out"], [0, 500, 107, 0])
        self.assertEqual(h.ex.counts[1], {"buys": 3, "sells": 5})
        self.assertEqual(h.ex.quotes()[1], Quote("wood", 100, 20, 18))

    def test_no_closed_cycle_gains_gold(self):
        h, p = self.h, self.p
        # Sweep from every start price: a round trip in either order loses gold.
        for item in GOODS:
            for price in range(20, 41):
                for first, second in (("buy", "sell"), ("sell", "buy")):
                    h.ex.prices[item] = price
                    gold = p.stock[2]
                    self.assertEqual(h.order(1, Order(self.home, first, item=item)), "")
                    self.assertEqual(h.order(1, Order(self.home, second, item=item)), "")
                    self.assertLess(p.stock[2], gold)
        # Random walks per good: whenever holdings return, gold has fallen.
        rng = Random(7)
        cycles = 0
        for item in GOODS:
            index = RESOURCES.index(item)
            held, gold = p.stock[index], p.stock[2]
            for _ in range(600):
                verb = rng.choice(("buy", "sell"))
                reason = h.order(1, Order(self.home, verb, item=item))
                self.assertIn(reason, ("", "resources"))
                if not reason and p.stock[index] == held:
                    cycles += 1
                    self.assertLess(p.stock[2], gold)
        self.assertGreater(cycles, 30)

    def test_rejected_market_orders_change_nothing(self):
        h, w = self.h, self.h.w
        poor = w.spawn(1, "market", (16, 14), foundation=True)
        house = w.spawn(1, "house", (20, 2))
        before = h.frozen()
        quotes = h.ex.quotes()
        w.players[1].stock[2] = 10
        w.players[1].stock[1] = 50
        low = h.frozen()
        cases = [
            (Order(self.home, "buy", item="gold"), "not_tradable"),
            (Order(self.home, "sell", item="gold"), "not_tradable"),
            (Order(self.home, "buy", item="iron"), "not_tradable"),
            (Order(self.home, "buy", item="food"), "resources"),
            (Order(self.home, "sell", item="wood"), "resources"),
            (Order(self.home, "tribute", 2, item="wood"), "resources"),
            (Order(self.home, "tribute", 1, item="food"), "self_tribute"),
            (Order(self.home, "tribute", 3, item="food"), "not_partner"),
            (Order(self.home, "tribute", 9, item="food"), "unknown_player"),
            (Order(self.home, "tribute", "2", item="food"), "unknown_player"),
            (Order(self.home, "tribute", 2, item="iron"), "unknown_item"),
            (Order(poor, "buy", item="food"), "not_market"),
            (Order(house, "buy", item="food"), "not_market"),
            (Order(self.cart, "buy", item="food"), "not_market"),
            (Order(self.home, "barter", item="food"), "unknown"),
        ]
        for order, reason in cases:
            self.assertEqual(h.ex.command(w, w.units[order.actor], order), reason, order)
            self.assertEqual(h.frozen(), low)
        self.assertEqual(h.order(3, Order(self.home, "buy", item="food")), "unavailable")
        self.assertEqual(h.order(1, Order(self.enemy, "buy", item="food")), "unavailable")
        self.assertEqual(h.ex.quotes(), quotes)
        self.assertNotEqual(before, low)
        w.players[1].stock[:] = list(RICH)


class TributeTests(Base):
    def test_tax_ledger_and_asymmetric_teams(self):
        h = world([Slot(1, team=4, stock=RICH), Slot(2, team=4, stock=RICH),
                   Slot(3, team=9, stock=RICH), Slot(4, stock=RICH), Slot(5, stock=RICH)],
                  tribute_tax=25, tribute_lot=150)
        self.audited = [h]
        w = h.w
        m = {k: w.spawn(k, "market", (6 + 12 * (k - 1), 6)) for k in w.players}
        self.assertEqual(h.order(1, Order(m[1], "tribute", 2, item="gold")), "")
        self.assertEqual(w.players[1].stock[2], 4850)
        self.assertEqual(w.players[2].stock[2], 5000 + 150 - 38)
        self.assertEqual(w.players[1].totals["trade_out"], [0, 0, 150, 0])
        self.assertEqual(w.players[2].totals["trade_in"], [0, 0, 112, 0])
        self.assertEqual(h.ex.metrics[1]["tribute_tax"], [0, 0, 38, 0])
        self.assertEqual(h.order(2, Order(m[2], "tribute", 1, item="stone")), "")
        self.assertEqual(h.order(3, Order(m[3], "tribute", 1, item="food")), "not_partner")
        # Two solo slots are separate sides even though both have team=None.
        self.assertEqual(h.order(4, Order(m[4], "tribute", 5, item="food")), "not_partner")
        w.players[2].defeated = True
        self.assertEqual(h.order(1, Order(m[1], "tribute", 2, item="food")), "defeated_player")
        self.assertEqual(h.ex.command(w, w.units[m[2]], Order(m[2], "tribute", 1, item="food")),
                         "unavailable")
        w.players[2].defeated = False
        total = sum(p.stock[i] for p in w.players.values() for i in range(4))
        self.assertEqual(total, 5 * 20000 - 38 - 38)


class RouteTests(Base):
    def test_round_trip_pays_once_after_real_movement(self):
        h = self.setup_land()
        w, p = h.w, h.w.players[1]
        h.kill(self.scout)
        h.step()
        # The handle remains in memory, but the target is no longer in sight.
        self.assertEqual(h.order(1, Order(self.cart, "trade", self.handle)), "no_visible_station")
        self.scout = w.spawn(1, "scout", (44.5, 6.5))
        h.step()
        self.assertEqual(h.order(1, Order(self.cart, "trade", self.handle)), "")
        own = {o.id: o for o in w.observe(1).own}
        self.assertEqual(own[self.cart].order, Order(self.cart, "trade", self.handle))
        self.assertEqual(h.ex.routes[self.cart]["phase"], "out")
        value = self.value(h, self.home, self.ally)
        self.assertEqual(value, 30)
        loaded = h.until(lambda: h.ex.routes[self.cart]["phase"] == "back")
        cart = w.units[self.cart]
        self.assertGreater(cart.x, 44)
        self.assertGreater(loaded / w.hz, 35)
        self.assertEqual(p.stock[2], 5000)
        h.until(lambda: h.ex.counts[1].get("trips"))
        self.assertEqual(p.stock[2], 5000 + value)
        self.assertEqual(p.totals["trade_in"], [0, 0, value, 0])
        self.assertLess(w.units[self.cart].x, 13)
        self.assertEqual(h.ex.routes[self.cart]["phase"], "out")
        h.until(lambda: h.ex.counts[1]["trips"] == 2)
        self.assertEqual(p.stock[2], 5000 + 2 * value)

    def test_repeat_clicks_neither_reset_nor_pay(self):
        once, spam = self.setup_land(), None
        spam = deepcopy(once)
        self.audited = [once, spam]
        o = Order(self.cart, "trade", self.handle)
        once.order(1, o)
        for _ in range(int(200 * once.w.hz)):
            self.assertEqual(spam.order(1, o), "")
            spam.step()
            once.step()
        self.assertEqual(once.frozen(), spam.frozen())
        self.assertEqual(once.ex.counts[1]["trips"], 2)
        self.assertEqual(once.ex.counts[1]["routes_started"], 1)

    def test_starting_away_from_home_goes_home_first(self):
        h = self.setup_land()
        w = h.w
        far = w.spawn(1, "trade_cart", (40.5, 2.5))
        self.assertEqual(h.order(1, Order(far, "trade", self.handle)), "")
        self.assertEqual(h.ex.routes[far]["phase"], "home")
        self.assertEqual(h.ex.routes[far]["home"], self.home)
        h.until(lambda: h.ex.routes[far]["phase"] == "out")
        self.assertLess(w.units[far].x, 13)
        self.assertEqual(w.players[1].stock[2], 5000)
        h.until(lambda: h.ex.counts[1].get("trips"))
        self.assertEqual(w.players[1].stock[2], 5000 + 30)

    def test_interruption_forfeits_loaded_goods(self):
        h = self.setup_land()
        w, p = h.w, h.w.players[1]
        trade = Order(self.cart, "trade", self.handle)
        h.order(1, trade)
        h.until(lambda: h.ex.routes[self.cart]["phase"] == "back")
        h.run(5)
        self.assertEqual(h.order(1, Order(self.cart, "move", point=(30.5, 3.5))), "")
        self.assertNotIn(self.cart, h.ex.routes)
        self.assertEqual(h.ex.metrics[1]["route_lost"], [0, 0, 30, 0])
        h.run(3)
        self.assertEqual(h.order(1, trade), "")
        self.assertEqual(h.ex.routes[self.cart]["phase"], "home")
        restart = w.tick
        h.until(lambda: h.ex.routes[self.cart]["phase"] == "out")
        self.assertEqual(p.stock[2], 5000)
        h.until(lambda: h.ex.counts[1].get("trips"))
        self.assertEqual(p.stock[2], 5030)
        self.assertGreater((w.tick - restart) / w.hz, 90)
        self.assertEqual(h.ex.counts[1]["routes_cancelled"], 1)

    def test_rejected_route_orders_change_nothing(self):
        h = self.setup_land()
        w = h.w
        house = w.spawn(2, "house", (46, 2))
        near = w.spawn(2, "market", (14, 6))
        found = w.spawn(2, "market", (40, 14), foundation=True)
        lonely = w.spawn(2, "trade_cart", (56.5, 2.5))
        villager = w.spawn(1, "villager", (10.5, 10.5))
        ship = w.spawn(1, "trade_ship", (20.5, 20.5))
        w.spawn(1, "scout", (22.5, 8.5))
        h.step()
        hd = {k: h.handle(1, k) for k in (house, near, found, self.enemy)}
        before = h.frozen()
        cases = [
            (Order(villager, "trade", self.handle), "not_trader"),
            (Order(self.home, "trade", self.handle), "not_trader"),
            (Order(self.cart, "trade", 999), "no_visible_station"),
            (Order(self.cart, "trade", 0), "no_visible_station"),
            (Order(self.cart, "trade", -1), "no_visible_station"),
            (Order(self.cart, "trade", 1.0), "no_visible_station"),
            (Order(self.cart, "trade", self.ally), "no_visible_station"),
            (Order(self.cart, "trade", self.enemy), "no_visible_station"),
            (Order(self.cart, "trade", self.home), "no_visible_station"),
            (Order(self.cart, "trade", hd[self.enemy]), "not_partner"),
            (Order(self.cart, "trade", hd[house]), "not_station"),
            (Order(self.cart, "trade", hd[found]), "not_station"),
            (Order(self.cart, "trade", hd[near]), "too_close"),
            (Order(ship, "trade", self.handle), "not_station"),
        ]
        for order, reason in cases:
            self.assertEqual(h.order(1, order), reason, order)
            self.assertEqual(h.frozen(), before)
        own_market = h.handle(2, self.home)
        self.assertIsNone(own_market)  # player 2 never saw player 1's market
        self.assertEqual(h.order(2, Order(lonely, "trade", 99)), "no_visible_station")
        self.assertEqual(h.order(2, Order(lonely, "trade", h.handle(2, self.scout))), "not_station")
        h.kill(self.home)
        self.audited = []
        before = h.frozen()
        self.assertEqual(h.order(1, Order(self.cart, "trade", self.handle)), "no_home_station")
        self.assertEqual(h.frozen(), before)

    def test_blocked_road_pauses_without_income_then_resumes(self):
        h = self.setup_land()
        w, p = h.w, h.w.players[1]
        h.order(1, Order(self.cart, "trade", self.handle))
        h.run(4)
        self.assertLess(w.units[self.cart].x, 20)
        walls = [w.spawn(3, "wall", (28.5, y + .5)) for y in range(16)]
        h.run(150)
        cart = w.units[self.cart]
        self.assertLess(cart.x, 28)
        self.assertEqual(h.ex.routes[self.cart]["phase"], "out")
        self.assertEqual(p.stock[2], 5000)
        self.assertGreater(w.counts["blocked"], 0)
        stuck = cart.pos
        h.run(20)
        self.assertEqual(w.units[self.cart].pos, stuck)
        for uid in walls:
            h.kill(uid)
        h.until(lambda: h.ex.counts[1].get("trips"))
        self.assertEqual(p.stock[2], 5030)

    def test_home_destroyed_ends_route_and_loses_cargo(self):
        h = self.setup_land()
        w, p = h.w, h.w.players[1]
        h.order(1, Order(self.cart, "trade", self.handle))
        h.until(lambda: h.ex.routes[self.cart]["phase"] == "back")
        h.run(10)
        h.kill(self.home)
        self.assertNotIn(self.cart, h.ex.routes)
        self.assertEqual(w.units[self.cart].order.verb, "idle")
        self.assertEqual(h.ex.metrics[1]["route_lost"], [0, 0, 30, 0])
        h.run(60)
        self.assertEqual(p.stock[2], 5000)

    def test_destination_destroyed_in_sight(self):
        h = self.setup_land()
        h.order(1, Order(self.cart, "trade", self.handle))
        h.run(10)
        h.kill(self.ally)  # player 1's scout watches it fall
        self.assertIn(self.cart, h.ex.routes)
        h.step()
        h.step()
        self.assertNotIn(self.cart, h.ex.routes)
        self.assertEqual(h.w.units[self.cart].order.verb, "idle")
        self.assertEqual(h.ex.counts[1]["routes_ended"], 1)

    def test_unseen_destination_loss_leaks_nothing(self):
        base = self.setup_land()
        base.order(1, Order(self.cart, "trade", self.handle))
        base.kill(self.scout)
        base.run(5)
        alive, razed = base, deepcopy(base)
        self.audited = [alive, razed]
        razed.kill(self.ally)
        stale = Order(self.cart, "trade", self.handle)
        sight = RULES.types["trade_cart"].sight
        from math import hypot
        ticks = 0
        limit = int(120 * alive.w.hz)  # about 40 s of travel are expected
        for ticks in range(limit + 1):
            a, b = alive.w.units[self.cart], razed.w.units[self.cart]
            if hypot(a.x - 50, a.y - 6) <= sight:
                break  # from here on the owner can see the site itself
            if ticks == limit:
                self.fail(f"cart did not come within sight of the site in {limit} ticks: {a.pos}")
            # Everything the owner or its cart can observe or do is identical.
            self.assertEqual((a.pos, a.order, a.path, a.path_goal, alive.ex.routes.get(self.cart)),
                             (b.pos, b.order, b.path, b.path_goal, razed.ex.routes.get(self.cart)))
            self.assertEqual(alive.w.observe(1), razed.w.observe(1))
            self.assertEqual(alive.order(1, stale), razed.order(1, stale))
            self.assertEqual(alive.order(1, stale), "")  # repeating keeps the route
            other = Order(self.cart, "trade", self.handle + 1000)
            self.assertEqual(alive.order(1, other), razed.order(1, other))
            alive.step()
            razed.step()
        self.assertGreater(ticks / alive.w.hz, 25)
        self.assertIn(self.cart, razed.ex.routes)
        razed.step()
        alive.step()
        self.assertNotIn(self.cart, razed.ex.routes)
        self.assertEqual(razed.w.units[self.cart].order.verb, "idle")
        alive.until(lambda: alive.ex.routes[self.cart]["phase"] == "back", 20)
        self.assertEqual(razed.w.players[1].stock, alive.w.players[1].stock)

    def test_trader_death_cleans_state(self):
        h = self.setup_land()
        w = h.w
        h.order(1, Order(self.cart, "trade", self.handle))
        h.until(lambda: h.ex.routes[self.cart]["phase"] == "back")
        knight = w.spawn(3, "knight", (w.units[self.cart].x - 2, 6.5))
        self.assertEqual(h.order(3, Order(knight, "attack", h.handle(3, self.cart))), "")
        h.until(lambda: self.cart not in w.units, 60)
        self.assertEqual(h.ex.state()["routes"], [])
        self.assertEqual(h.ex.metrics[1]["route_lost"], [0, 0, 30, 0])
        self.assertEqual(h.ex.counts[1]["routes_ended"], 1)
        self.assertIn(knight, w.units)

    def test_plan_without_route_goes_idle(self):
        h = self.setup_land()
        u = h.w.units[self.cart]
        u.assign(Order(self.cart, "trade", self.handle))
        h.step()
        self.assertEqual(u.order.verb, "idle")
        h.ex.plan(h.w, h.w.units[self.home], {})  # non-trade orders are ignored


class PermissionTests(Base):
    def test_defeated_partner_stops_routes_and_new_trade(self):
        h = self.setup_land()
        w, p = h.w, h.w.players[1]
        h.order(1, Order(self.cart, "trade", self.handle))
        h.until(lambda: h.ex.routes[self.cart]["phase"] == "back")
        w.players[2].defeated = True
        h.step()
        self.assertNotIn(self.cart, h.ex.routes)
        self.assertEqual(w.units[self.cart].order.verb, "idle")
        self.assertEqual(h.ex.metrics[1]["route_lost"], [0, 0, 30, 0])
        before = h.frozen()
        self.assertEqual(h.order(1, Order(self.cart, "trade", self.handle)), "defeated_player")
        self.assertEqual(h.order(1, Order(self.home, "tribute", 2, item="gold")), "defeated_player")
        self.assertEqual(h.frozen(), before)
        h.run(120)
        self.assertEqual(p.stock[2], 5000)

    def test_partner_method_overrides_alliance(self):
        h = self.setup_land(kind=PartnerWorld)
        w = h.w
        self.assertTrue(w.allied(1, 2))
        w.spawn(1, "scout", (22.5, 8.5))
        h.step()
        enemy = h.handle(1, self.enemy)
        before = h.frozen()
        # Allied without a trade agreement: a truce or alliance is not commerce.
        self.assertEqual(h.order(1, Order(self.home, "tribute", 2, item="food")), "not_partner")
        self.assertEqual(h.order(1, Order(self.cart, "trade", self.handle)), "not_partner")
        self.assertEqual(h.frozen(), before)
        # Not allied but with an agreement.
        w.deals.add(frozenset((1, 3)))
        self.assertEqual(h.order(1, Order(self.home, "tribute", 3, item="food")), "")
        self.assertEqual(w.players[3].stock[0], 5070)
        self.assertEqual(h.order(1, Order(self.cart, "trade", enemy)), "")
        h.run(5)
        w.deals.clear()
        h.step()
        self.assertNotIn(self.cart, h.ex.routes)
        self.assertEqual(w.units[self.cart].order.verb, "idle")
        w.deals.add(frozenset((1, 2)))
        self.assertEqual(h.order(1, Order(self.cart, "trade", self.handle)), "")
        h.until(lambda: h.ex.counts[1].get("trips"))
        self.assertEqual(w.players[1].stock[2], 5030)

    def test_tribute_conservation_is_checked_per_resource(self):
        h = self.setup_land()
        h.order(1, Order(self.home, "tribute", 2, item="food"))
        h.ex.check(h.w)
        h.ex.metrics[1]["tribute_tax"] = [0, 30, 0, 0]  # same total, wrong resource
        with self.assertRaisesRegex(AssertionError, "tribute not conserved for food"):
            h.ex.check(h.w)
        h.ex.metrics[1]["tribute_tax"] = [30, 0, 0, 0]


class RestoreTests(Base):
    def loaded(self):
        h = self.setup_land()
        h.order(1, Order(self.cart, "trade", self.handle))
        h.order(1, Order(self.home, "tribute", 2, item="wood"))
        h.until(lambda: h.ex.routes[self.cart]["phase"] == "back")
        h.run(3)
        return h, json.loads(json.dumps(h.ex.state()))

    def attach(self, h, state):
        return Harness(deepcopy(h.w), Exchange.restore(state))

    def test_round_trip_binds_and_continues_identically(self):
        h, state = self.loaded()
        route = state["routes"][0]
        self.assertEqual((route["phase"], route["cargo"]), ("back", 30))
        self.assertEqual(route["anchor"], [50, 6])
        copy = self.attach(h, state)
        copy.ex.bind(copy.w)
        self.audited = [h, copy]
        for x in (h, copy):
            x.until(lambda: x.ex.counts[1].get("trips"))
        self.assertEqual(h.frozen(), copy.frozen())

    def test_forged_structure_is_rejected_on_restore(self):
        h, state = self.loaded()
        self.audited = [h]

        def edit(fn):
            s = deepcopy(state)
            fn(s)
            return s

        route = lambda s: s["routes"][0]
        forged = [
            lambda s: route(s).update(cargo=31),
            lambda s: route(s).update(cargo=True),
            lambda s: route(s).update(cargo=30.0),
            lambda s: route(s).update(cargo=-1),
            lambda s: route(s).update(phase="out"),
            lambda s: route(s).update(phase="fly"),
            lambda s: route(s).update(span=1e9),
            lambda s: route(s).update(span=float("inf")),
            lambda s: route(s).update(anchor=[50]),
            lambda s: route(s).update(anchor="50,6"),
            lambda s: route(s).pop("anchor"),
            lambda s: route(s).update(extra=1),
            lambda s: route(s).update(owner=2),
            lambda s: route(s).update(home=self.ally),
            lambda s: route(s).update(dest=self.home),
            lambda s: route(s).update(handle=self.ally),
            lambda s: route(s).update(own=True, handle=route(s)["dest"]),
            lambda s: route(s).update(ship=1),
            lambda s: route(s).update(unit=5),
            lambda s: s["routes"].append(deepcopy(route(s))),
            lambda s: s.update(routes={}),
            lambda s: s["prices"].update(food=10 ** 6),
            lambda s: s["prices"].update(gold=1),
            lambda s: s.update(extra=1),
            lambda s: s.pop("counts"),
            lambda s: s["metrics"]["1"].update(route_income=[0, 0, -5, 0]),
            lambda s: s["metrics"]["1"].update(free_gold=[0, 0, 5, 0]),
            lambda s: s["metrics"]["1"].update(route_lost=[0, 0, 5]),
            lambda s: s["metrics"].update({"01": {}}),
            lambda s: s["metrics"].update({"x": {}}),
            lambda s: s["counts"]["1"].update(trips=-1),
            lambda s: s["counts"]["1"].update(bonus=1),
            lambda s: s["config"].update(lot=0),
        ]
        for i, fn in enumerate(forged):
            with self.assertRaises(ValueError, msg=f"forgery {i}"):
                Exchange.restore(edit(fn))

    def test_forged_binding_is_rejected_before_any_change(self):
        h, state = self.loaded()
        self.audited = [h]
        w = h.w
        far = w.spawn(1, "trade_cart", (30.5, 2.5))
        other = w.spawn(1, "market", (24, 2))
        state = json.loads(json.dumps(h.ex.state()))
        hd = self.handle + 1

        def moved(s, dx):
            r = s["routes"][0]
            r["anchor"] = [50 + dx, 6]
            r["span"] = ((50 + dx - 6) ** 2) ** .5
            r["cargo"] = h.ex.route_value(r["span"])

        def span_only(s):
            r = s["routes"][0]
            r["span"] = 60.0
            r["cargo"] = h.ex.route_value(60.0)

        forged = [
            ("trader", lambda s: s["routes"][0].update(unit=far)),
            ("trader", lambda s: s["routes"][0].update(unit=self.scout)),
            ("trader", lambda s: s["routes"][0].update(unit=(1 << 32) + 999)),
            ("home", lambda s: s["routes"][0].update(home=other)),
            ("home", lambda s: s["routes"][0].update(home=self.scout)),
            ("handle", lambda s: s["routes"][0].update(dest=self.enemy)),
            ("order", lambda s: s["routes"][0].update(handle=hd)),
            ("cargo", lambda s: moved(s, 6)),
            ("cargo", span_only),
            ("ledger", lambda s: s["metrics"]["1"].update(route_income=[0, 0, 500, 0])),
            ("ledger", lambda s: s["metrics"]["2"].update(tribute_received=[0, 100, 0, 0])),
            ("player", lambda s: s["counts"].update({"9": {"trips": 1}})),
        ]
        for label, fn in forged:
            s = deepcopy(state)
            fn(s)
            ex = Exchange.restore(s)
            copy = Harness(deepcopy(w), ex)
            before = copy.frozen()
            with self.assertRaises(ValueError, msg=label):
                ex.bind(copy.w)
            # First use binds lazily: every entry point refuses the same way.
            cart = copy.w.units[self.cart]
            for call in (lambda: ex.plan(copy.w, cart, {}),
                         lambda: ex.command(copy.w, cart, Order(self.cart, "trade", self.handle)),
                         lambda: ex.cancel(copy.w, cart), lambda: ex.check(copy.w)):
                self.assertRaises(ValueError, call)
            self.assertEqual(copy.frozen(), before, label)

    def test_first_use_from_on_death_binds_the_dying_trader(self):
        h, state = self.loaded()
        copy = self.attach(h, state)
        self.audited = [copy]
        copy.kill(self.cart)
        self.assertEqual(copy.ex.routes, {})
        self.assertEqual(copy.ex.metrics[1]["route_lost"], [0, 0, 30, 0])


class SeaAndNamesTests(Base):
    def test_ship_route_with_custom_type_names(self):
        rules = make_rules(market="bazaar", cart="caravan", dock="harbor", ship="cog")
        config = dict(market="bazaar", trade_cart="caravan", dock="harbor", trade_ship="cog",
                      ship_percent=150)
        h = world(rules=rules, **config)
        self.audited = [h]
        w = h.w
        home = w.spawn(1, "harbor", (10.5, 17.5))
        dest = w.spawn(2, "harbor", (50.5, 17.5))
        w.spawn(1, "scout", (50.5, 13.5))
        cog = w.spawn(1, "cog", (14.5, 19.5))
        caravan = w.spawn(1, "caravan", (20.5, 6.5))
        handle = h.handle(1, dest)
        self.assertEqual(h.order(1, Order(caravan, "trade", handle)), "not_station")
        self.assertEqual(h.order(1, Order(cog, "trade", handle)), "")
        value = self.value(h, home, dest, ship=True)
        self.assertEqual(value, round(value))
        self.assertEqual(value, (40 * 40 // 100 + 10) * 3 // 2)
        h.until(lambda: h.ex.counts[1].get("trips"))
        self.assertEqual(w.players[1].stock[2], 5000 + value)
        defaults = Harness(w, Exchange())
        self.assertEqual(defaults.order(1, Order(cog, "trade", handle)), "not_trader")

    def test_own_routes_for_a_single_seat(self):
        h = world([Slot(1, stock=RICH), Slot(2, stock=RICH)], own_routes=True)
        self.audited = [h]
        w = h.w
        a = w.spawn(1, "market", (6, 6))
        b = w.spawn(1, "market", (40, 6))
        cart = w.spawn(1, "trade_cart", (9, 6))
        self.assertEqual(Harness(w, Exchange()).order(1, Order(cart, "trade", b)), "no_visible_station")
        self.assertEqual(h.order(1, Order(cart, "trade", b)), "")
        self.assertEqual(h.ex.routes[cart]["home"], a)
        self.assertEqual(w.observe(1).own[-1].order, Order(cart, "trade", b))
        h.until(lambda: h.ex.counts[1].get("trips"))
        self.assertEqual(w.players[1].stock[2], 5000 + self.value(h, a, b))
        h.order(1, Order(cart, "trade", b))
        h.run(5)
        h.kill(b)  # own station: the owner knows at once
        self.assertNotIn(cart, h.ex.routes)


class DeterminismTests(Base):
    def build(self):
        h = world()
        w = h.w
        self.m1 = w.spawn(1, "market", (6, 6))
        self.m2 = w.spawn(2, "market", (50, 6))
        self.c1 = [w.spawn(1, "trade_cart", (9, 5 + i)) for i in range(3)]
        self.c2 = [w.spawn(2, "trade_cart", (47, 5 + i)) for i in range(2)]
        w.spawn(1, "scout", (44.5, 6.5))
        w.spawn(2, "scout", (12.5, 6.5))
        h.step()
        for c in self.c1:
            self.assertEqual(h.order(1, Order(c, "trade", h.handle(1, self.m2))), "")
        for c in self.c2:
            self.assertEqual(h.order(2, Order(c, "trade", h.handle(2, self.m1))), "")
        h.order(1, Order(self.m1, "buy", item="stone"))
        h.order(2, Order(self.m2, "sell", item="stone"))
        h.order(1, Order(self.m1, "tribute", 2, item="wood"))
        return h

    def test_multiseat_deterministic_copy_and_serialization(self):
        first, second = self.build(), self.build()
        self.audited = [first, second]
        first.run(100)
        second.run(100)
        self.assertEqual(first.frozen(), second.frozen())
        fork = deepcopy(first)
        restored = Harness(deepcopy(first.w), Exchange.restore(json.loads(json.dumps(first.ex.state()))))
        self.assertEqual(restored.ex.state(), first.ex.state())
        self.audited += [fork, restored]
        for h in (first, fork, restored):
            h.run(150)
        self.assertEqual(first.frozen(), fork.frozen())
        self.assertEqual(first.frozen(), restored.frozen())
        self.assertGreaterEqual(first.ex.counts[1]["trips"], 3)
        self.assertGreaterEqual(first.ex.counts[2]["trips"], 2)
        fork.order(1, Order(self.m1, "buy", item="food"))
        self.assertNotEqual(fork.ex.prices, first.ex.prices)
        self.assertRaises(ValueError, Exchange.restore, {"schema": "x"})


if __name__ == "__main__":
    unittest.main()
