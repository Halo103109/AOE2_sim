"""World-level systems wiring: endgame, exchange and relations behind World(systems=...).

Everything runs through World.issue/step/advance, sim.run.run or the Session
save/load interface. No test replaces the simulation clock or the controller loop.
"""
from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
import tempfile
import unittest

from sim import Grid, Order, Rules, Slot, World, arena
from sim.economy import audit
from sim.match import Match, openings, setup
from sim.model import SystemsView, View
from sim.run import run
from sim.session import Session

RULES = Rules.load(Path(__file__).resolve().parents[1] / "standard.json")
RICH = (5000, 5000, 5000, 5000)
OPEN = {"locked_teams": False, "shared_vision": True, "truce_s": 5}
ALL = {"endgame": {"detail": True}, "exchange": {}, "relations": OPEN}


def make(slots=None, systems=ALL, victory="conquest", limit_s=900, **kw):
    slots = slots or [Slot(1, 1, stock=RICH, age=3), Slot(2, 1, stock=RICH, age=3),
                      Slot(3, 2, stock=RICH, age=3)]
    return World(Grid.plain(64, 24), slots, rules=RULES, hz=4, victory=victory,
                 limit_s=limit_s, systems=systems, **kw)


def one(w, owner, order):
    """Submit a single command through World.issue and return its reason."""
    (seat, actor, reason), = w.issue({owner: [order]})
    assert (seat, actor) == (owner, order.actor)
    return reason


def events(w, kind):
    return [e for e in w.events if e["event"] == kind]


def pact(w, a, ua, b, ub, name="alliance"):
    """Offer and accept through real commands; each commits at the end of a step."""
    assert one(w, a, Order(ua, "offer_" + name, b)) == ""
    w.step()
    assert one(w, b, Order(ub, "accept_" + name, a)) == ""
    w.step()


class Compatibility(unittest.TestCase):
    def scene(self, systems):
        w = make(systems=systems, victory="last_standing")
        a = w.spawn(1, "knight", (10, 10))
        b = w.spawn(3, "knight", (12, 10), hp=30)
        w.spawn(2, "barracks", (40.5, 18.5))
        w.issue({1: [Order(a, "attack", w.contact_id(1, b))]})
        return w

    def test_absent_or_empty_systems_is_the_original_engine(self):
        legacy, empty = self.scene(None), self.scene({})
        for w in (legacy, empty):
            w.advance(until=20)
            self.assertIsNone(w.systems)
            self.assertIs(type(w.observe(1)), View)
        self.assertEqual(legacy.checksum(), empty.checksum())
        self.assertEqual(legacy.events, empty.events)
        self.assertEqual(legacy.outcome, {"status": "win", "winners": [1, 2]})
        fresh = self.scene(None)
        self.assertEqual(one(fresh, 1, Order((1 << 32) + 1, "resign")), "unknown")
        self.assertEqual(one(fresh, 1, Order((1 << 32) + 1, "buy", item="food")), "unknown")
        self.assertTrue(legacy.partner(1, 2) and not legacy.partner(1, 3))

    def test_systems_state_is_part_of_the_checksum(self):
        a, b = make(), make()
        for w in (a, b):
            w.spawn(1, "market", (6, 6))
        self.assertEqual(a.checksum(), b.checksum())
        self.assertEqual(one(a, 1, Order((1 << 32) + 1, "buy", item="food")), "")
        self.assertNotEqual(a.checksum(), b.checksum())
        self.assertNotEqual(make(systems={"exchange": {"lot": 50}}).checksum(),
                            make(systems={"exchange": {}}).checksum())

    def test_invalid_settings_raise(self):
        for bad in ("exchange", ["endgame"], {"bogus": {}}, {"exchange": {"lot": 0}},
                    {"relations": {"truce_s": -1}}, {"endgame": {"victory": "kingdom"}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                make(systems=bad)
        w = make(systems={"endgame": {"alive": {"units": ["dragon"]}}})
        w.spawn(1, "barracks", (5.5, 5.5))
        with self.assertRaises(ValueError):                 # rules check on the first tick
            w.step()

    def test_endgame_owns_the_single_victory_mode_and_limit(self):
        w = make(systems={"endgame": {"victory": "conquest", "time": {"limit_s": 20}}},
                 victory="sandbox", limit_s=300)
        self.assertEqual((w.limit, w.victory), (80, "conquest"))
        for k in (1, 2, 3):
            w.spawn(k, "barracks", (5.5 + 20 * (k - 1), 5.5))
        result = run(w, {}, interval=1)
        self.assertEqual((w.tick, result["status"]), (80, "timeout"))
        self.assertEqual(result["systems"]["endgame"]["reason"], "timeout")
        self.assertEqual(make(systems={"exchange": {}}, limit_s=30).limit, 120)


class Market(unittest.TestCase):
    def test_buy_sell_quotes_events_and_trade_ledger_audit(self):
        w = make()
        m = w.spawn(1, "market", (6, 6))
        v = w.spawn(1, "villager", (12, 12))
        w.spawn(3, "barracks", (50.5, 18.5))
        p = w.players[1]
        self.assertEqual(w.observe(1).quotes[0], ("food", 100, 100, 67))
        self.assertEqual(one(w, 1, Order(m, "buy", item="food")), "")
        self.assertEqual(p.stock, [5100, 5000, 4900, 5000])
        self.assertEqual(w.observe(1).quotes[0], ("food", 100, 103, 70))
        w.step()
        self.assertEqual(one(w, 1, Order(m, "sell", item="wood")), "")
        self.assertEqual(p.stock, [5100, 4900, 4967, 5000])
        self.assertEqual(one(w, 1, Order(v, "buy", item="food")), "not_market")
        self.assertEqual(one(w, 3, Order(m, "buy", item="food")), "unavailable")
        self.assertEqual(p.totals["trade_in"], [100, 0, 67, 0])
        self.assertEqual(p.totals["trade_out"], [0, 100, 100, 0])
        self.assertEqual([e["event"] for e in w.events if e["event"].startswith("market")],
                         ["market_buy", "market_sell"])
        audit(w)
        p.stock[2] += 1
        with self.assertRaises(AssertionError):
            audit(w)

    def test_controller_loop_trades_through_run(self):
        w = make()
        m = w.spawn(1, "market", (6, 6))
        w.spawn(3, "barracks", (50.5, 18.5))

        def buyer(view):
            return [Order(m, "buy", item="stone")] if view.stock[2] >= 500 else []
        run(w, {1: buyer}, interval=1, until=10)
        self.assertEqual(w.counts["market_buy"], 10)
        self.assertEqual(w.players[1].stock[3], 6000)


class Tribute(unittest.TestCase):
    def test_partner_tribute_and_relations(self):
        w = make()
        markets = {k: w.spawn(k, "market", (6 + 20 * (k - 1), 6)) for k in (1, 2, 3)}
        knights = {k: w.spawn(k, "knight", (6 + 20 * (k - 1), 16)) for k in (1, 3)}
        self.assertEqual(one(w, 1, Order(markets[1], "tribute", 2, item="wood")), "")
        self.assertEqual(w.players[2].stock[1], 5070)        # 30% destroyed
        self.assertEqual(one(w, 1, Order(knights[1], "tribute", 2, item="wood")), "not_market")
        w.step()
        self.assertEqual(one(w, 1, Order(markets[1], "tribute", 3, item="wood")), "not_partner")
        pact(w, 1, knights[1], 3, knights[3], "truce")           # protection only
        self.assertTrue(w.allied(1, 3) and not w.partner(1, 3))
        self.assertEqual(one(w, 1, Order(markets[1], "tribute", 3, item="wood")), "not_partner")
        w.advance(until=10)                                      # the truce expired
        self.assertFalse(w.allied(1, 3))
        pact(w, 1, knights[1], 3, knights[3])
        self.assertTrue(w.partner(1, 3))
        self.assertEqual(one(w, 1, Order(markets[1], "tribute", 3, item="gold")), "")
        self.assertEqual(w.players[3].stock[2], 5070)
        audit(w)


class Diplomacy(unittest.TestCase):
    def test_truce_clears_hostile_orders_and_expires(self):
        w = make()
        a = w.spawn(1, "knight", (20, 10))
        talker = w.spawn(1, "knight", (2, 2))
        b = w.spawn(3, "knight", (22, 10))
        w.spawn(2, "barracks", (50.5, 18.5))
        self.assertEqual(one(w, 1, Order(a, "attack", w.contact_id(1, b))), "")
        self.assertEqual(one(w, 1, Order(talker, "offer_truce", 3)), "")
        w.step()
        self.assertEqual(one(w, 3, Order(b, "accept_truce", 1)), "")
        w.step()
        self.assertEqual(w.units[a].order.verb, "idle")          # cleared by Relations
        self.assertEqual(events(w, "pact_began")[0]["pact"], "truce")
        self.assertEqual(one(w, 1, Order(a, "attack", w.contact_id(1, b))), "no_visible_enemy")
        hp = (w.units[a].hp, w.units[b].hp)
        w.advance(until=w.time + 4)
        self.assertEqual((w.units[a].hp, w.units[b].hp), hp)     # no auto-targeting
        w.advance(until=w.time + 2)
        self.assertEqual(events(w, "pact_ended")[0]["reason"], "expired")
        self.assertEqual(one(w, 1, Order(a, "attack", w.contact_id(1, b))), "")

    def test_offers_are_private_and_teams_lock_by_default(self):
        w = make()
        u = {k: w.spawn(k, "knight", (6 + 20 * (k - 1), 16)) for k in (1, 2, 3)}
        self.assertEqual(one(w, 1, Order(u[1], "offer_alliance", 3)), "")
        w.step()
        self.assertEqual(w.observe(3).relations.incoming[0][:2], (1, "alliance"))
        self.assertEqual(w.observe(1).relations.outgoing[0][:2], (3, "alliance"))
        self.assertEqual(w.observe(2).relations.incoming, ())
        self.assertEqual(w.observe(2).relations.outgoing, ())
        self.assertEqual(one(w, 1, Order(u[1], "offer_alliance", 2)), "fixed_team")
        locked = make(systems={"relations": {}})
        k = locked.spawn(1, "knight", (6, 16))
        self.assertEqual(one(locked, 1, Order(k, "offer_alliance", 3)), "teams_locked")


class Vision(unittest.TestCase):
    def scene(self, shared):
        slots = [Slot(k, stock=RICH, age=3) for k in (1, 2, 3, 4)]
        w = make(slots, systems={"relations": dict(OPEN, shared_vision=shared)}, victory="sandbox")
        eye = {1: w.spawn(1, "scout", (4, 4)), 2: w.spawn(2, "scout", (30, 4)),
               4: w.spawn(4, "scout", (58, 20))}
        near = w.spawn(3, "knight", (34, 4))     # seen by 2 only
        far = w.spawn(3, "knight", (58, 16))     # seen by 4 only
        pact(w, 1, eye[1], 2, eye[2])
        pact(w, 2, eye[2], 4, eye[4])
        return w, near, far

    def test_shared_sight_reaches_direct_partners_only(self):
        w, near, far = self.scene(True)
        seen = lambda k: {c.id for c in w.observe(k).visible}
        handle = lambda k, uid: w.contact_id(k, uid)
        self.assertEqual(w.observe(1).vision, (1, 2))
        self.assertEqual(w.observe(2).vision, (1, 2, 4))
        self.assertIn(handle(1, near), seen(1))
        self.assertIsNone(handle(1, far))                       # 4 is a partner's partner
        self.assertIn(handle(2, far), seen(2))
        self.assertEqual(w.observe(1).partners, (1, 2))
        self.assertEqual(w.observe(3).vision, (3,))

    def test_without_sharing_each_seat_sees_alone(self):
        w, near, far = self.scene(False)
        self.assertEqual(w.observe(1).vision, (1,))
        self.assertIsNone(w.contact_id(1, near))
        self.assertIn(w.contact_id(2, near), {c.id for c in w.observe(2).visible})


class Routes(unittest.TestCase):
    def scene(self):
        w = make()
        self.home = w.spawn(1, "market", (6, 6))
        self.ally = w.spawn(2, "market", (50, 6))
        self.enemy = w.spawn(3, "market", (30, 18))
        self.cart = w.spawn(1, "trade_cart", (9, 6))
        w.spawn(1, "scout", (44.5, 6.5))
        self.handle = w.contact_id(1, self.ally)
        return w

    def test_route_pays_and_is_private(self):
        w = self.scene()
        self.assertEqual(one(w, 1, Order(self.cart, "trade", self.ally)), "no_visible_station")
        self.assertEqual(one(w, 1, Order(self.cart, "trade", self.handle)), "")
        self.assertEqual(w.observe(1).routes, ((self.cart, self.handle, "out", 0),))
        self.assertEqual(w.observe(2).routes, ())
        run(w, {}, interval=1, until=150)
        paid = events(w, "trade_delivered")
        self.assertTrue(paid and paid[0]["gold"] == 30)
        self.assertEqual(w.players[1].totals["trade_in"][2], 30 * len(paid))
        audit(w)

    def test_replacing_or_losing_the_trader_ends_the_route(self):
        w = self.scene()
        self.assertEqual(one(w, 1, Order(self.cart, "trade", self.handle)), "")
        w.advance(until=5)
        self.assertEqual(one(w, 1, Order(self.cart, "move", point=(9, 12))), "")
        self.assertEqual(events(w, "trade_ended")[-1]["reason"], "cancelled")
        self.assertEqual(w.observe(1).routes, ())
        self.assertEqual(one(w, 1, Order(self.cart, "trade", self.handle)), "")
        w.kill(w.units[self.cart], 0)                    # World.kill -> on_removed
        self.assertEqual(events(w, "trade_ended")[-1]["reason"], "trader_lost")
        self.assertEqual(w.systems.exchange.routes, {})
        w.step()
        audit(w)


class Resignation(unittest.TestCase):
    def scene(self):
        w = make()
        tcs = {k: w.spawn(k, "town_center", (8 + 24 * (k - 1), 8)) for k in (1, 2, 3)}
        w.spawn(2, "house", (30, 20))
        return w, tcs

    def test_resign_timing_queue_and_team_settlement(self):
        w, tcs = self.scene()
        self.assertEqual(one(w, 2, Order(tcs[2], "train", item="villager")), "")
        self.assertEqual(w.players[2].reserved, 1)
        self.assertEqual(one(w, 1, Order(tcs[1], "resign", 3)), "not_own_seat")
        self.assertEqual(one(w, 1, Order(tcs[3], "resign")), "unavailable")
        self.assertEqual(one(w, 2, Order(tcs[2], "resign", 2)), "")
        self.assertTrue(w.observe(2).resign_pending)
        self.assertIn(tcs[2], w.units)                          # takes effect at the tick end
        w.step()
        p = w.players[2]
        self.assertTrue(p.defeated)
        self.assertEqual((p.pop, p.reserved, p.housing), (0, 0, 0))
        self.assertEqual(events(w, "interrupted")[0]["item"], "villager")
        self.assertIsNone(w.outcome)                           # seat 1 fights on for team 1
        self.assertEqual(one(w, 2, Order(tcs[2], "resign")), "unavailable")
        audit(w)
        self.assertEqual(one(w, 3, Order(tcs[3], "resign")), "")
        w.step()
        self.assertEqual(w.outcome, {"status": "win", "winners": [1, 2], "reason": "resign"})
        self.assertEqual(run(w, {})["systems"]["endgame"]["players"][1]["status"], "resigned")

    def test_simultaneous_resignations_draw(self):
        w, tcs = self.scene()
        w.issue({1: [Order(tcs[1], "resign")], 2: [Order(tcs[2], "resign")],
                 3: [Order(tcs[3], "resign")]})
        w.step()
        self.assertEqual(w.outcome, {"status": "draw", "winners": [], "reason": "resign"})


SCENARIO = {
    "schema": "sim.scenario.v1", "map": {"width": 64, "height": 24}, "hz": 4,
    "victory": "conquest", "limit_s": 600, "systems": ALL,
    "slots": [{"id": 1, "team": 1, "stock": list(RICH), "age": 3},
              {"id": 2, "team": 1, "stock": list(RICH), "age": 3},
              {"id": 3, "team": 2, "stock": list(RICH), "age": 3}],
    "units": [{"label": "m1", "owner": 1, "kind": "market", "pos": [6, 6]},
              {"label": "m2", "owner": 2, "kind": "market", "pos": [50, 6]},
              {"label": "m3", "owner": 3, "kind": "market", "pos": [30, 18]},
              {"label": "cart", "owner": 1, "kind": "trade_cart", "pos": [9, 6]},
              {"label": "eye", "owner": 1, "kind": "scout", "pos": [44.5, 6.5]},
              {"label": "k3", "owner": 3, "kind": "knight", "pos": [30, 12]}],
}


class SessionReplay(unittest.TestCase):
    def own(self, s, seat, kind):
        return next(u.id for u in s.observe(seat).own if u.kind == kind)

    def test_each_command_saves_loads_and_replays(self):
        s = Session.scenario(SCENARIO, rules=RULES.export())
        self.assertEqual(s.manual, (1, 2, 3))
        m1, m2, m3 = (self.own(s, k, "market") for k in (1, 2, 3))
        k3, cart = self.own(s, 3, "knight"), self.own(s, 1, "trade_cart")
        station = next(c.id for c in s.observe(1).visible if c.owner == 2 and c.kind == "market")
        script = [
            {1: [dict(actor=m1, verb="buy", item="food")], 2: [], 3: []},
            {1: [dict(actor=m1, verb="sell", item="wood")], 2: [], 3: []},
            {1: [dict(actor=m1, verb="tribute", target=2, item="stone")], 2: [], 3: []},
            {1: [dict(actor=cart, verb="trade", target=station)], 2: [], 3: []},
            {1: [], 2: [dict(actor=m2, verb="offer_truce", target=3)], 3: []},
            {1: [], 2: [], 3: [dict(actor=k3, verb="accept_truce", target=2)]},
            {1: [], 2: [], 3: [dict(actor=m3, verb="resign")]},
        ]
        for batch in script:
            s.step(batch)
            for seat, orders in batch.items():
                if orders:
                    self.assertEqual([r.accepted for r in s.receipts(seat)], [True], (seat, orders))
        self.assertEqual(s.turn.status, "win")
        self.assertEqual(s.turn.winners, (1, 2))
        report = s.referee_report()
        self.assertEqual(report["systems"]["exchange"]["counts"]["1"]["buys"], 1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "systems.session"
            digest = s.save(path)
            loaded = Session.load(path, expected=digest)
            self.assertEqual(loaded.checksum, s.checksum)
            self.assertEqual(loaded.referee_report(), report)
            frames = Session.replay(path, 1)
            self.assertEqual(len(frames), len(script) + 1)
            self.assertIsInstance(frames[-1].view, SystemsView)
            self.assertEqual(frames[-1].view, s.observe(1))
            middle = Session.load(path, at=3)
            middle.control(manual=(1, 2, 3))
            for batch in script[3:]:
                middle.step(batch)
            self.assertEqual(middle.checksum, s.checksum)

    def test_seat_validation_for_manual_commands(self):
        s = Session.scenario(SCENARIO, rules=RULES.export())
        m1 = self.own(s, 1, "market")
        cart = self.own(s, 1, "trade_cart")
        ally = s._world.contact_id(1, next(u for u in s._world.units.values()
                                           if u.owner == 2 and u.kind == "market").id)
        raw = next(u for u in s._world.units.values() if u.owner == 2 and u.kind == "market").id
        bad = [dict(actor=m1, verb="resign", target=3), dict(actor=m1, verb="tribute", target=1, item="food"),
               dict(actor=m1, verb="tribute", target=9, item="food"), dict(actor=m1, verb="buy"),
               dict(actor=cart, verb="trade", target=raw), dict(actor=m1, verb="offer_alliance", target=1),
               dict(actor=self.own(s, 3, "market"), verb="resign")]
        for order in bad:
            with self.subTest(order=order), self.assertRaises(ValueError):
                s.step({1: [order], 2: [], 3: []})
        self.assertEqual(s.tick, 0)                              # nothing advanced
        s.step({1: [dict(actor=cart, verb="trade", target=ally)], 2: [], 3: []})
        self.assertTrue(s.receipts(1)[0].accepted)


class Constructors(unittest.TestCase):
    def test_match_book_and_arena_settings(self):
        book = deepcopy(openings())
        book["systems"] = {"endgame": {"detail": True}, "relations": {}}
        w, bots = setup(Match(teams=(1, 1, 2), limit_s=30, hz=2), book=book, trace=True)
        self.assertEqual(set(w.systems.modules), {"endgame", "relations"})
        result = run(w, bots, interval=3)
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(result["systems"]["endgame"]["reason"], "timeout")
        plain, _ = setup(Match(teams=(1, 2), limit_s=30, hz=2))
        self.assertIsNone(plain.systems)

        game = arena.Arena(arena.Army("knight:2"), arena.Army("archer:2"), limit_s=40,
                           systems={"endgame": {"detail": True}})
        result = arena.play(game, seed=2)
        self.assertEqual(result["settings"]["systems"], {"endgame": {"detail": True}})
        self.assertIn(result["status"], ("win", "draw", "timeout"))
        self.assertNotIn("systems", arena.play(arena.Arena(arena.Army("knight:2"),
                                                           arena.Army("archer:2"), limit_s=10))["settings"])
        s = Session.arena(asdict(game) | {"left": "knight:2", "right": "archer:2"})
        while not s.done:
            s.step({k: [] for k in s.required})
        self.assertEqual(Session.loads(s.dumps()).checksum, s.checksum)
        self.assertEqual(json.loads(s.dumps())["payload"]["start"]["config"]["systems"],
                         {"endgame": {"detail": True}})


if __name__ == "__main__":
    unittest.main()
