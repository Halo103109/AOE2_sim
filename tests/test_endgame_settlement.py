"""Endgame settlement driven directly on real worlds, without World._finish."""
from copy import deepcopy
from dataclasses import dataclass, fields
import json
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.rules import Spec
from sim.endgame import Endgame, normalize


def mute(w):
    """Run World.step without its built-in settlement. The module settles instead."""
    w._finish = lambda: None
    return w


def tick(w, eg, intents=None):
    w.step(intents)
    return eg.finish(w)


def play(w, eg, until, intents=None):
    if intents:
        w.issue(intents)
    target = w.ticks(until)
    while w.tick < target and w.outcome is None:
        tick(w, eg)
    return w.outcome


def monument_rules():
    cfg = Rules.load().export()
    cfg["types"]["monument"] = dict(hp=300, footprint=3, seconds=5, sight=4, cost=[0, 0, 0, 0])
    return Rules.from_dict(cfg)


MONUMENTS = monument_rules()


NATIVE_PRODUCERS = "producers" in {f.name for f in fields(Spec)}

if not NATIVE_PRODUCERS:
    @dataclass(frozen=True, slots=True)
    class MultiSpec(Spec):
        """Stand-in for rules that predate Spec.producers."""
        producers: tuple = ()


def multi_rules(extra):
    """Reference rules where some types name extra production buildings."""
    if NATIVE_PRODUCERS:
        cfg = Rules.load().export()
        cfg["label"] = "multi-producer"
        for name, sites in extra.items():
            cfg["types"][name]["producers"] = list(sites)
        return Rules.from_dict(cfg)
    base = Rules.load()
    specs = [MultiSpec(**{f.name: getattr(s, f.name) for f in fields(Spec)},
                       producers=tuple(extra.get(name, ()))) for name, s in base.types.items()]
    return Rules("multi-producer", specs, base.techs.values(), dict(base.rates), dict(base.supplies))


def world(slots, **kw):
    kw.setdefault("victory", "conquest")
    kw.setdefault("hz", 4)
    return mute(World(Grid.plain(60, 40), slots, **kw))


def kinds(w, owner):
    return sorted(u.kind for u in w.units.values() if u.owner == owner)


class LegacyCompatibility(unittest.TestCase):
    """Empty configuration: same ticks, outcome, events and checksum as World._finish."""

    def compare(self, build, script, until):
        legacy = build()
        new = mute(build())
        eg = Endgame({})
        for at, intents in script:
            legacy.advance(intents, until=at)
            play(new, eg, at, intents)
        legacy.advance(until=until)
        play(new, eg, until)
        self.assertIsNotNone(legacy.outcome)
        self.assertEqual(new.outcome, legacy.outcome)
        self.assertEqual(new.tick, legacy.tick)
        self.assertEqual(new.events, legacy.events)
        self.assertEqual(new.checksum(), legacy.checksum())
        self.assertEqual(new.result(), legacy.result())
        audit(new)
        return new, eg

    def test_double_knockout_is_a_draw(self):
        def build():
            w = World(Grid.plain(20, 15), [Slot(3), Slot(8)], victory="last_standing")
            w.spawn(3, "knight", (6, 6), hp=1)
            w.spawn(8, "knight", (7, 6), hp=1)
            return w
        a, b = (3 << 32) + 1, (8 << 32) + 1
        w, _ = self.compare(build, [(0, {3: [Order(a, "attack", b)], 8: [Order(b, "attack", a)]})], 5)
        self.assertEqual(w.outcome, {"status": "draw", "winners": []})

    def test_last_arrow_in_flight_turns_a_win_into_a_draw(self):
        def build():
            w = World(Grid.plain(20, 15), [Slot(3), Slot(8)], victory="last_standing")
            w.spawn(3, "archer", (4.5, 7.5), hp=1)
            w.spawn(8, "archer", (8.25, 7.5), hp=1)
            return w
        x, y = (3 << 32) + 1, (8 << 32) + 1
        w, _ = self.compare(build, [(.25, {3: [Order(x, "attack", y)]}),
                                    (.5, {8: [Order(y, "attack", x)]})], 5)
        deaths = [e["tick"] for e in w.events if e["event"] == "death"]
        self.assertEqual(deaths, [5, 6])            # the side was alone for one tick
        self.assertEqual((w.tick, w.outcome["status"]), (6, "draw"))

        hasty = mute(build())
        eg = Endgame({"await_shots": False, "detail": True})
        play(hasty, eg, .25, {3: [Order(x, "attack", y)]})
        play(hasty, eg, .5, {8: [Order(y, "attack", x)]})
        play(hasty, eg, 5)
        self.assertEqual(hasty.tick, 5)
        self.assertEqual(hasty.outcome, {"status": "win", "winners": [3], "reason": "last_standing"})

    def test_team_win_credits_defeated_teammate_and_unordered_ids(self):
        def build():
            w = World(Grid.plain(30, 15), [Slot(6, 4), Slot(9), Slot(2, 4)], victory="conquest")
            w.spawn(9, "militia", (8, 6), hp=1)
            w.spawn(2, "knight", (7, 6))
            w.spawn(6, "house", (25, 10))       # not a producer: seat 6 falls at once
            return w
        k, m = (2 << 32) + 1, (9 << 32) + 1
        w, _ = self.compare(build, [(0, {2: [Order(k, "attack", m)]})], 10)
        self.assertEqual(w.outcome, {"status": "win", "winners": [2, 6]})
        self.assertEqual([e["owner"] for e in w.events if e["event"] == "defeated"], [6, 9])

    def test_timeouts_in_every_mode(self):
        for mode in ("sandbox", "conquest", "last_standing"):
            with self.subTest(mode=mode):
                def build():
                    w = World(Grid.plain(40, 15), [Slot(5), Slot(11)], victory=mode, limit_s=3)
                    w.spawn(5, "barracks", (4.5, 4.5))
                    w.spawn(11, "barracks", (34.5, 4.5))
                    return w
                w, _ = self.compare(build, [], 10)
                self.assertEqual((w.tick, w.outcome), (12, {"status": "timeout", "winners": []}))

    def test_timeout_wins_over_a_pending_last_arrow(self):
        def build():
            w = World(Grid.plain(20, 15), [Slot(3), Slot(8)], victory="last_standing", limit_s=1.25)
            w.spawn(3, "archer", (4.5, 7.5), hp=1)
            w.spawn(8, "archer", (8.25, 7.5), hp=1)
            return w
        x, y = (3 << 32) + 1, (8 << 32) + 1
        w, _ = self.compare(build, [(.25, {3: [Order(x, "attack", y)]}),
                                    (.5, {8: [Order(y, "attack", x)]})], 5)
        self.assertEqual((w.tick, w.outcome["status"]), (5, "timeout"))


class Elimination(unittest.TestCase):
    def test_mixed_teams_and_solo_seats_with_sparse_ids(self):
        w = world([Slot(40, 9), Slot(7), Slot(13, 9), Slot(21, 2), Slot(22, 2)])
        posts = {}
        for i, k in enumerate((7, 13, 21, 22, 40)):
            posts[k] = w.spawn(k, "militia", (5 + 11 * i, 30))
        eg = Endgame({"detail": True})
        self.assertIsNone(tick(w, eg))
        w.kill(w.units[posts[7]], 0)                          # solo seat out
        self.assertIsNone(tick(w, eg))
        w.kill(w.units[posts[21]], 0)                         # team 2 still alive via 22
        self.assertIsNone(tick(w, eg))
        self.assertEqual(eg.standings(w)["players"][2]["status"], "eliminated")
        w.kill(w.units[posts[22]], 0)
        self.assertEqual(tick(w, eg), {"status": "win", "winners": [13, 40], "reason": "conquest"})
        side = {s["side"]: s for s in eg.standings(w)["sides"]}
        self.assertEqual(side["team:9"]["players"], [13, 40])
        self.assertFalse(side["solo:7"]["active"])

    def test_simultaneous_final_blows_three_way(self):
        w = world([Slot(5), Slot(12), Slot(30)], victory="last_standing")
        a = w.spawn(5, "knight", (10, 10), hp=1)
        b = w.spawn(12, "knight", (11, 10), hp=1)
        c = w.spawn(30, "knight", (10.5, 10.8), hp=1)
        eg = Endgame({"detail": True})
        play(w, eg, 5, {5: [Order(a, "attack", b)], 12: [Order(b, "attack", c)],
                        30: [Order(c, "attack", a)]})
        self.assertEqual(w.outcome, {"status": "draw", "winners": [], "reason": "last_standing"})
        self.assertEqual(w.counts["death"], 3)

    def test_configured_alive_categories(self):
        def scene():
            w = world([Slot(3), Slot(8)])
            w.spawn(3, "town_center", (6, 6))
            w.spawn(3, "knight", (4, 20))
            w.spawn(8, "barracks", (50.5, 30.5))
            w.spawn(8, "stable", (40.5, 10.5), foundation=True)
            w.spawn(8, "villager", (55, 35))
            return w
        cases = [({}, None),
                 ({"alive": {"units": [], "producers": False, "economy": True}}, [3]),
                 ({"alive": {"units": ["cavalry"]}}, None),
                 ({"alive": {"units": ["cavalry"], "producers": False}}, [3]),
                 ({"alive": {"units": ["villager"], "producers": False}}, [8]),
                 ({"alive": {"units": [], "producers": False, "buildings": ["stable"]}}, []),
                 ({"alive": {"units": [], "producers": False, "buildings": ["stable"],
                             "foundations": True}}, [8]),
                 ({"alive": {"units": ["knight"], "producers": False, "buildings": ["stable"]}}, [3])]
        for cfg, winners in cases:
            with self.subTest(cfg=cfg):
                w = scene()
                out = tick(w, Endgame(cfg))
                self.assertEqual(out and out["winners"], winners)
        # Without counting foundations, a lone construction site does not keep a seat alive.
        w = scene()
        w.kill(w.units[(8 << 32) + 1], 0)
        w.kill(w.units[(8 << 32) + 3], 0)
        self.assertEqual(tick(w, Endgame({}))["winners"], [3])
        w = scene()
        w.kill(w.units[(8 << 32) + 1], 0)
        w.kill(w.units[(8 << 32) + 3], 0)
        self.assertIsNone(tick(w, Endgame({"alive": {"foundations": True}})))

    def test_garrison_counts_only_when_configured(self):
        for garrisoned, result in ((True, None), (False, [3])):
            w = world([Slot(3), Slot(8)])
            w.spawn(3, "barracks", (5.5, 5.5))
            tower = w.spawn(8, "house", (40, 30))
            v = w.spawn(8, "villager", (38.6, 30))
            w.units[v].inside, w.units[tower].capacity_used = tower, 1
            out = tick(w, Endgame({"alive": {"garrisoned": garrisoned, "producers": False,
                                             "buildings": ["barracks"]}}))
            self.assertEqual(out and out["winners"], result)

    def test_eliminated_leftovers_can_be_cleared(self):
        for mode, deaths in (("keep", 0), ("remove", 0), ("kill", 2)):
            w = world([Slot(3), Slot(8)])
            w.spawn(3, "barracks", (5.5, 5.5))
            w.spawn(8, "house", (40, 30))
            w.spawn(8, "wall", (45.5, 30.5))
            eg = Endgame({"eliminated": mode})
            self.assertEqual(tick(w, eg)["winners"], [3])
            self.assertEqual(len(kinds(w, 8)), 2 if mode == "keep" else 0)
            self.assertEqual(w.counts["death"], deaths)
            self.assertEqual(w.players[8].housing, 5 if mode == "keep" else 0)
            audit(w)


class Resignation(unittest.TestCase):
    def test_requests_are_queued_and_validated(self):
        w = world([Slot(3), Slot(8)])
        w.spawn(3, "barracks", (5.5, 5.5))
        w.spawn(8, "barracks", (50.5, 30.5))
        eg = Endgame({})
        self.assertEqual(eg.resign(w, 99), "unknown_player")
        self.assertEqual(eg.resign(w, True), "unknown_player")
        self.assertEqual(eg.resign(w, 8), "")
        self.assertEqual(eg.resign(w, 8), "pending")
        self.assertEqual(kinds(w, 8), ["barracks"])           # nothing happens yet
        self.assertEqual(eg.state()["pending"], [8])
        self.assertEqual(tick(w, eg), {"status": "win", "winners": [3]})
        self.assertEqual(kinds(w, 8), [])
        self.assertEqual(eg.resign(w, 3), "finished")
        self.assertEqual(eg.standings(w)["players"][1]["status"], "resigned")
        names = [e["event"] for e in w.events if e["tick"] == 1]
        self.assertEqual(names[-4:], ["removed", "resigned", "defeated", "ended"])

        w = world([Slot(3), Slot(8)], victory="sandbox")
        self.assertEqual(Endgame({}).resign(w, 3), "sandbox")
        w = world([Slot(3), Slot(8)])
        self.assertEqual(Endgame({"resign": {"allowed": False}}).resign(w, 3), "disabled")
        w.spawn(3, "barracks", (5.5, 5.5))
        w.spawn(8, "barracks", (50.5, 30.5))
        w.spawn(8, "knight", (50.5, 20.5))
        eg = Endgame({"alive": {"units": [], "producers": False, "buildings": ["barracks"]}})
        w.kill(w.units[(8 << 32) + 1], 0)
        tick(w, eg)
        self.assertEqual(eg.resign(w, 8), "finished")

    def busy_seat(self, mode):
        """Seat 8 has a garrison, a queue, cargo, a farm, a foundation and a shot in flight."""
        w = world([Slot(3, 1), Slot(8, 2, stock=(500, 500, 500, 500)), Slot(4, 1), Slot(6, 2)])
        w.spawn(3, "barracks", (5.5, 5.5))
        w.spawn(6, "barracks", (5.5, 35.5))             # 8's ally keeps the match running
        target = w.spawn(4, "knight", (20, 20))
        tc = w.spawn(8, "town_center", (40, 30))
        w.spawn(8, "house", (45, 30))
        w.spawn(8, "farm", (40, 35))
        w.spawn(8, "barracks", (50.5, 20.5), foundation=True)
        inside = w.spawn(8, "villager", (37.5, 30))
        carrier = w.spawn(8, "villager", (37.5, 33))
        w.units[carrier].cargo, w.units[carrier].cargo_kind = 7, "wood"
        w.players[8].log_cost("collected", (0, 7, 0, 0))
        archer = w.spawn(8, "archer", (23.4, 20))
        hunter = w.spawn(4, "scout", (23.4, 26))
        play(w, Endgame({}), 0, {8: [Order(inside, "board", tc), Order(tc, "train", item="villager"),
                                    Order(archer, "attack", target)],
                                4: [Order(hunter, "attack", w.contact_id(4, archer))]})
        eg = Endgame({"resign": {"mode": mode}, "detail": True})
        while not (w.units[inside].inside and w.shots):
            tick(w, eg)
        self.assertEqual(w.players[8].reserved, 1)
        hp = w.units[target].hp
        self.assertEqual(eg.resign(w, 8), "")
        self.assertIsNone(tick(w, eg))
        self.assertEqual(w.units[hunter].order.verb, "attack")
        return w, eg, target, hp

    def test_resign_clears_garrison_queue_fire_and_accounts(self):
        for mode in ("remove", "kill"):
            with self.subTest(mode=mode):
                w, eg, target, hp = self.busy_seat(mode)
                p = w.players[8]
                self.assertEqual(kinds(w, 8), [])
                self.assertEqual((p.pop, p.reserved, p.housing, p.defeated), (0, 0, 0, True))
                self.assertFalse([s for s in w.shots if s.owner == 8])
                audit(w)
                losses = sum(n for (k, _), n in w.losses.items() if k == 8)
                self.assertEqual(losses, 7 if mode == "kill" else 0)
                last = [e for e in w.events if e["event"] == "resigned"][-1]
                self.assertEqual((last["removed"], last["voided"]), (7, 1))
                for _ in range(8):
                    tick(w, eg)
                self.assertEqual(w.units[target].hp, hp)       # the voided arrow never lands
                self.assertFalse([v for v in w.grid.solid.values() if v >> 32 == 8])
                self.assertFalse([u for u in w.units.values() if u.order.verb == "attack"])
                self.assertEqual(w.observe(3).visible, ())
                self.assertEqual(w.issue({8: [Order((8 << 32) + 1, "idle")]})[0][2], "unavailable")

    def test_ally_keeps_fighting_after_a_teammate_resigns(self):
        for credit, winners in (("team", [3, 11]), ("survivors", [11])):
            w = world([Slot(11, 6), Slot(3, 6), Slot(5)])
            w.spawn(3, "barracks", (5.5, 5.5))
            knight = w.spawn(11, "knight", (20, 20))
            enemy = w.spawn(5, "militia", (22, 20), hp=1)
            eg = Endgame({"credit": credit})
            self.assertEqual(eg.resign(w, 3), "")
            self.assertIsNone(tick(w, eg))
            self.assertEqual(kinds(w, 3), [])
            self.assertEqual(eg.state()["defeats"], [{"owner": 3, "tick": 1, "cause": "resigned"}])
            out = play(w, eg, 10, {11: [Order(knight, "attack", w.contact_id(11, enemy))]})
            self.assertEqual(out, {"status": "win", "winners": winners})

    def test_same_tick_resignations(self):
        cases = [((Slot(2, 1), Slot(4, 1), Slot(6, 3), Slot(8, 3)), (2, 4), ("win", [6, 8])),
                 ((Slot(2), Slot(4), Slot(6)), (2, 4, 6), ("draw", [])),
                 ((Slot(2), Slot(4), Slot(6)), (6, 2), ("win", [4])),
                 ((Slot(2, 1), Slot(4, 1), Slot(6)), (4,), None)]
        for slots, quitters, result in cases:
            with self.subTest(quitters=quitters):
                w = world(list(slots))
                for i, s in enumerate(slots):
                    w.spawn(s.id, "barracks", (5.5 + 12 * i, 5.5))
                eg = Endgame({"detail": True})
                for k in quitters:
                    self.assertEqual(eg.resign(w, k), "")
                out = tick(w, eg)
                self.assertEqual(out and (out["status"], out["winners"]), result)
                if result:
                    self.assertEqual(out["reason"], "resign")
                defeated = [e["owner"] for e in w.events if e["event"] == "defeated"]
                self.assertEqual(defeated, sorted(quitters))

    def test_resign_waits_for_foreign_shots_in_flight(self):
        w = world([Slot(3), Slot(8), Slot(9)], victory="last_standing")
        x = w.spawn(3, "archer", (4.5, 7.5), hp=1)
        y = w.spawn(9, "archer", (8.25, 7.5))
        w.spawn(8, "barracks", (50.5, 30.5))
        eg = Endgame({})
        w.issue({3: [Order(x, "attack", w.contact_id(3, y))]})
        while not w.shots:
            tick(w, eg)
        self.assertGreater(w.shots[0].due, w.tick + 1)
        eg.resign(w, 8)
        w.kill(w.units[y], 0)
        self.assertIsNone(tick(w, eg))          # seat 3's own arrow is still flying
        play(w, eg, 5)
        self.assertEqual(w.outcome, {"status": "win", "winners": [3]})


class Wonders(unittest.TestCase):
    def scene(self, slots=(Slot(3, 1), Slot(5, 1), Slot(8)), **cfg):
        w = world(list(slots), rules=MONUMENTS, limit_s=600)
        for i, s in enumerate(slots):
            w.spawn(s.id, "barracks", (5.5 + 15 * i, 5.5))
        rule = {"kinds": ["monument"], "hold_s": 10}
        rule.update(cfg)
        return w, Endgame({"wonder": rule, "detail": True})

    def test_team_monument_built_from_a_foundation(self):
        w, eg = self.scene()
        site = w.spawn(5, "monument", (30.5, 20.5), foundation=True)
        v = w.spawn(5, "villager", (28.5, 20.5))
        play(w, eg, 1, {5: [Order(v, "finish", site)]})
        self.assertEqual(eg.state()["wonders"], [])
        while w.units[site].builders_needed:
            self.assertIsNone(tick(w, eg))
        start = w.tick
        self.assertEqual(eg.state()["wonders"], [{"id": site, "owner": 5, "kind": "monument",
                                                 "start": start}])
        row = next(s for s in eg.standings(w)["sides"] if s["side"] == "team:1")
        self.assertEqual(row["wonders"][0]["remaining_s"], 10)
        play(w, eg, 100)
        self.assertEqual(w.tick, start + 40)
        self.assertEqual(w.outcome, {"status": "win", "winners": [3, 5], "reason": "wonder"})

    def test_destroying_or_capturing_resets_the_clock(self):
        w, eg = self.scene()
        first = w.spawn(8, "monument", (30.5, 20.5))
        play(w, eg, 5)                                  # started at tick 1
        w.kill(w.units[first], 0)
        tick(w, eg)
        again = w.spawn(8, "monument", (30.5, 20.5))    # rebuilt on the same tiles
        play(w, eg, 12)
        self.assertIsNone(w.outcome)                    # an old clock would have ended at tick 41
        resets = [e for e in w.events if e["event"] == "wonder_reset"]
        self.assertEqual([(e["actor"], e["cause"], e["held"]) for e in resets], [(first, "destroyed", 20)])
        w.units[again].owner = 3                        # hand the same building to another seat
        restart = w.tick + 1
        tick(w, eg)
        self.assertEqual(eg.wonders[again], {"owner": 3, "kind": "monument", "start": restart})
        self.assertEqual([e["cause"] for e in w.events if e["event"] == "wonder_reset"][-1], "captured")
        play(w, eg, 100)
        self.assertEqual(w.tick, restart + 40)
        self.assertEqual(w.outcome["winners"], [3, 5])

    def test_rival_monuments_completed_together(self):
        for tie in ("draw", "continue"):
            with self.subTest(tie=tie):
                w, eg = self.scene(tie=tie)
                ours = w.spawn(3, "monument", (30.5, 20.5))
                theirs = w.spawn(8, "monument", (50.5, 30.5))
                play(w, eg, 11)
                if tie == "draw":
                    self.assertEqual(w.outcome, {"status": "draw", "winners": [], "reason": "wonder",
                                                 "tied": [3, 5, 8]})
                    self.assertEqual(w.tick, 41)
                    continue
                self.assertIsNone(w.outcome)
                w.kill(w.units[theirs], 0)
                self.assertEqual(tick(w, eg)["winners"], [3, 5])
                self.assertIn(ours, eg.wonders)

    def test_resigned_or_eliminated_owner_loses_the_clock(self):
        w, eg = self.scene()
        w.spawn(5, "monument", (30.5, 20.5))
        late = w.spawn(8, "monument", (50.5, 30.5))
        play(w, eg, 2)
        eg.resign(w, 5)
        tick(w, eg)
        self.assertEqual(list(eg.wonders), [late])      # ally 3 continues without the clock
        play(w, eg, 100)
        self.assertEqual(w.outcome["winners"], [8])

        w, eg = self.scene(slots=(Slot(3), Slot(8)))
        w.spawn(8, "monument", (50.5, 30.5))
        play(w, eg, 2)
        w.kill(w.units[(8 << 32) + 1], 0)               # barracks gone, monument alone
        self.assertEqual(tick(w, eg)["winners"], [3])
        self.assertEqual(w.events[-2]["event"], "wonder_reset")

    def test_zero_hold_wins_on_completion(self):
        w, eg = self.scene(slots=(Slot(3), Slot(8)), hold_s=0)
        w.spawn(8, "monument", (50.5, 30.5))
        self.assertEqual(tick(w, eg), {"status": "win", "winners": [8], "reason": "wonder"})


class Timer(unittest.TestCase):
    def scene(self, limit_s=None, **cfg):
        """Two humans in team 4 against one AI seat with sparse ids."""
        limit_s = limit_s or cfg.get("time", {}).get("limit_s") or 2
        w = world([Slot(9, 4), Slot(2, 4), Slot(17)], limit_s=limit_s)
        w.spawn(9, "barracks", (5.5, 5.5))
        w.spawn(2, "archer", (8, 12))
        w.spawn(17, "barracks", (50.5, 30.5))
        w.spawn(17, "knight", (40, 30))
        w.spawn(17, "knight", (40, 32))
        cfg.setdefault("time", {"tiebreak": "score"})
        cfg.setdefault("detail", True)
        return w, Endgame(cfg)

    def test_score_breakdown_decides_at_the_limit(self):
        w, eg = self.scene()
        play(w, eg, 5)
        self.assertEqual(w.tick, 8)
        # barracks 175 + archer 70 = 245 against barracks 175 + 2 knights 270 = 445.
        self.assertEqual(w.outcome, {"status": "win", "winners": [17], "reason": "score",
                                     "scores": {"team:4": 245, "solo:17": 445}})
        table = eg.standings(w)
        self.assertEqual(table["reason"], "score")
        parts = {p["id"]: p["parts"] for p in table["players"]}
        self.assertEqual((parts[2]["units"], parts[9]["buildings"], parts[17]["units"]), (70, 175, 270))
        json.dumps(table)

    def test_weights_aggregate_margin_and_ties(self):
        cases = [({"weights": {"buildings": 1}}, ("draw", []), [2, 9, 17]),
                 ({"weights": {"buildings": 1, "units": 1}, "aggregate": "mean"}, ("win", [17]), []),
                 ({"weights": {"units": -1}}, ("win", [2, 9]), []),
                 ({"weights": {"units": 1}, "margin": 200}, ("draw", []), [2, 9, 17]),
                 ({"weights": {"units": 1}, "margin": 199}, ("win", [17]), [])]
        for score, result, tied in cases:
            with self.subTest(score=score):
                w, eg = self.scene(score=score)
                out = play(w, eg, 5)
                self.assertEqual((out["status"], out["winners"]), result)
                self.assertEqual(out.get("tied", []), tied)

    def test_losses_and_survivor_eligibility(self):
        w, eg = self.scene(score={"weights": {"losses": 1}})
        w.kill(w.units[(2 << 32) + 1], 0)
        w.kill(w.units[(9 << 32) + 1], 0)               # team 4 is eliminated
        tick(w, eg)
        self.assertEqual(w.outcome["winners"], [17])
        self.assertEqual(w.outcome["reason"], "conquest")
        w, eg = self.scene(score={"weights": {"losses": 1}})
        w.kill(w.units[(2 << 32) + 1], 0)
        play(w, eg, 5)
        self.assertEqual((w.outcome["winners"], w.outcome["scores"]), ([2, 9], {"team:4": 70, "solo:17": 0}))

    def test_limit_override_and_plain_draw(self):
        w, eg = self.scene(time={"limit_s": 1, "tiebreak": "draw"})
        play(w, eg, 5)
        self.assertEqual((w.tick, w.outcome), (4, {"status": "draw", "winners": [], "reason": "time",
                                                   "tied": [2, 9, 17]}))
        w, eg = self.scene(time={"limit_s": 3.1})
        self.assertEqual(eg.standings(w)["limit_s"], 3.25)
        play(w, eg, 10)
        self.assertEqual(w.tick, 13)
        # The controller derives World(limit_s) from the same value; a mismatch is refused.
        for limit_s, cfg_s in ((2, 3.1), (3, 3.1), (3.3, 3.1)):
            with self.subTest(world=limit_s, config=cfg_s):
                w, eg = self.scene(limit_s=limit_s, time={"limit_s": cfg_s})
                with self.assertRaises(ValueError):
                    eg.finish(w)
        w, eg = self.scene(limit_s=3.05, time={"limit_s": 3.1})   # both round up to tick 13
        self.assertIsNone(tick(w, eg))


class StateAndBranches(unittest.TestCase):
    def scene(self):
        w = world([Slot(3, 1), Slot(5, 1), Slot(8)], rules=MONUMENTS, limit_s=30)
        for i, k in enumerate((3, 5, 8)):
            w.spawn(k, "barracks", (5.5 + 15 * i, 5.5))
        w.spawn(8, "monument", (50.5, 30.5))
        eg = Endgame({"wonder": {"kinds": ["monument"], "hold_s": 5}, "time": {"tiebreak": "score"}})
        return w, eg

    def test_json_restore_and_forks_replay_identically(self):
        w, eg = self.scene()
        play(w, eg, 2)
        self.assertEqual(eg.resign(w, 5), "")
        raw = json.loads(json.dumps(eg.state()))
        self.assertEqual(Endgame.load(raw).state(), eg.state())
        branch, restored = deepcopy(w), Endgame.load(raw)
        resumed, copied = deepcopy(w), deepcopy(eg)
        play(w, eg, 30)
        play(branch, restored, 30)
        play(resumed, copied, 30)
        for other, settle in ((branch, restored), (resumed, copied)):
            self.assertEqual(other.events, w.events)
            self.assertEqual(other.checksum(), w.checksum())
            self.assertEqual(settle.state(), eg.state())
        self.assertEqual(w.outcome, {"status": "win", "winners": [8]})

    def test_branch_divergence_and_guards(self):
        w, eg = self.scene()
        play(w, eg, 2)
        old_world, old_eg = deepcopy(w), deepcopy(eg)
        w.kill(w.units[(8 << 32) + 2], 0)
        play(w, eg, 40)
        self.assertEqual(w.outcome["status"], "win")
        self.assertEqual(w.tick, 120)
        play(old_world, old_eg, 40)
        self.assertEqual(old_world.tick, 21)        # monument held 5 s from tick 1
        # Stale or mismatched states are refused instead of silently mixing timelines.
        fresh, _ = self.scene()
        with self.assertRaises(ValueError):
            Endgame.load(old_eg.state()).finish(fresh)           # world is older than the state
        tick(fresh, Endgame({}))
        with self.assertRaises(ValueError):
            eg2 = Endgame({})
            eg2.finish(fresh)
            eg2.finish(fresh)                                    # twice on the same tick
        other = world([Slot(3, 1), Slot(5), Slot(8)], rules=MONUMENTS)
        done, done_eg = deepcopy(w), deepcopy(eg)
        self.assertEqual(done_eg.finish(done), done.outcome)     # idempotent once settled
        stale = Endgame.load({**self.scene()[1].state(), "roster": [[3, "team:1"], [5, "team:1"],
                                                                  [8, "solo:8"]], "tick": 0})
        with self.assertRaises(ValueError):
            stale.finish(other)                                  # different teams
        legacy = World(Grid.plain(20, 15), [Slot(3), Slot(8)], victory="last_standing")
        legacy.step()
        with self.assertRaises(ValueError):
            Endgame({}).finish(legacy)                           # already settled by World


class Configuration(unittest.TestCase):
    def test_defaults_and_rejections(self):
        self.assertEqual(normalize({}), normalize(None))
        self.assertEqual(normalize({})["victory"], None)
        bad = [[], {"unknown": 1}, {"victory": "kingdom"}, {"await_shots": 1},
               {"credit": "all"}, {"eliminated": "hide"}, {"detail": "yes"},
               {"alive": {"units": "some"}}, {"alive": {"units": ["a", "a"]}},
               {"alive": {"producers": 0}}, {"alive": {"towers": True}},
               {"resign": {"mode": "keep"}}, {"resign": []},
               {"wonder": {"kinds": [], "hold_s": 1}}, {"wonder": {"kinds": ["x"]}},
               {"wonder": {"kinds": ["x"], "hold_s": -1}}, {"wonder": {"kinds": ["x"], "hold_s": True}},
               {"wonder": {"kinds": ["x"], "hold_s": 1, "tie": "first"}},
               {"time": {"limit_s": 0}}, {"time": {"limit_s": float("nan")}},
               {"time": {"tiebreak": "kills"}}, {"score": {"weights": {"kills": 1}}},
               {"score": {"weights": {"units": float("inf")}}}, {"score": {"aggregate": "median"}},
               {"score": {"margin": -1}}, {"objective": {"tie": "first"}},
               {"objective": {"enabled": True}}, {"objective": None}]
        for cfg in bad:
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                Endgame(cfg)

    def test_rules_dependent_rejections_happen_on_first_finish(self):
        cases = [({"alive": {"units": ["dragon"]}}, "conquest"),
                 ({"alive": {"buildings": ["knight"]}}, "conquest"),
                 ({"wonder": {"kinds": ["wonder"], "hold_s": 5}}, "conquest"),
                 ({"wonder": {"kinds": ["monument"], "hold_s": 5}}, "sandbox"),
                 ({"time": {"tiebreak": "score"}}, "sandbox"),
                 ({"victory": "conquest"}, "single side")]
        for cfg, mode in cases:
            with self.subTest(cfg=cfg):
                if mode == "single side":
                    w = mute(World(Grid.plain(20, 15), [Slot(3, 1), Slot(4, 1)], rules=MONUMENTS))
                else:
                    w = world([Slot(3), Slot(8)], victory=mode, rules=MONUMENTS)
                with self.assertRaises(ValueError):
                    Endgame(cfg).finish(w)
        bad_states = [{}, {"schema": "sim.endgame.v1", "tick": -1},
                      {"schema": "sim.endgame.v1", "pending": [3, 3]},
                      {"schema": "sim.endgame.v1", "defeats": [{"owner": 3, "tick": 1, "cause": "x"}]},
                      {"schema": "sim.endgame.v1", "outcome": {"status": "lost"}},
                      {"schema": "sim.endgame.v1", "extra": 1}]
        for state in bad_states:
            with self.subTest(state=state), self.assertRaises(ValueError):
                Endgame.load(state)

    def test_override_victory_and_documented_sample(self):
        w = world([Slot(3), Slot(8)], victory="sandbox")
        w.spawn(3, "house", (5, 5))
        self.assertEqual(tick(w, Endgame({"victory": "last_standing"}))["winners"], [3])
        sample = {
            "victory": "conquest", "await_shots": True, "credit": "team", "detail": True,
            "alive": {"units": "all", "garrisoned": True, "producers": True, "economy": False,
                      "buildings": ["monument"], "foundations": False},
            "resign": {"allowed": True, "mode": "remove"}, "eliminated": "keep",
            "wonder": {"kinds": ["monument"], "hold_s": 300, "tie": "draw"},
            "objective": {"tie": "draw"},
            "time": {"limit_s": 3600, "tiebreak": "score"},
            "score": {"weights": {"units": 1, "buildings": 1, "delivered": 1, "losses": -0.5,
                                  "wonder": 2}, "aggregate": "sum", "margin": 0}}
        self.assertEqual(normalize(json.loads(json.dumps(sample))), sample)


class ReviewRegressions(unittest.TestCase):
    """Production buildings from ``producers``, frozen queues, removal hook."""

    def test_extra_producers_count_as_production_and_recovery(self):
        extra = {"villager": ("castle",), "militia": ("tower",)}

        def scene(rules):
            w = world([Slot(3), Slot(8), Slot(9)], rules=rules)
            w.spawn(3, "barracks", (5.5, 5.5))
            w.spawn(8, "castle", (40, 30))
            w.spawn(9, "tower", (55, 5))
            return w
        cases = [(multi_rules(extra), {}, None),
                 (multi_rules(extra), {"alive": {"units": [], "producers": False, "economy": True}}, [8]),
                 (multi_rules({}), {}, [3]),
                 (Rules.load(), {}, [3])]
        for rules, cfg, winners in cases:
            with self.subTest(rules=rules.label, cfg=cfg):
                w = scene(rules)
                out = tick(w, Endgame(cfg))
                self.assertEqual(out and out["winners"], winners)

    def frozen_queue_scene(self):
        w = world([Slot(3), Slot(8, stock=(1000, 1000, 1000, 1000), age=2), Slot(5)])
        w.spawn(3, "town_center", (6, 6))
        w.spawn(5, "town_center", (6, 34))
        barracks = w.spawn(8, "barracks", (30.5, 30.5))
        smith = w.spawn(8, "smith", (40.5, 30.5))
        w.spawn(8, "house", (50, 35))
        eg = Endgame({"alive": {"producers": False, "buildings": ["town_center"]}})
        w.issue({8: [Order(barracks, "train", item="militia"), Order(smith, "research", item="fletching")]})
        return w, eg, barracks, smith

    def test_eliminated_seat_keeps_structures_but_queues_are_settled_once(self):
        w, eg, barracks, smith = self.frozen_queue_scene()
        p = w.players[8]
        stock = list(p.stock)
        self.assertEqual(p.reserved, 1)
        self.assertIsNone(tick(w, eg))
        self.assertTrue(p.defeated)
        self.assertEqual(kinds(w, 8), ["barracks", "house", "smith"])
        self.assertEqual((p.reserved, w.units[barracks].queue, w.units[smith].queue), (0, [], []))
        self.assertEqual(p.stock, stock)                               # paid, not refunded
        militia, fletching = w.rules.types["militia"].cost, w.rules.techs["fletching"].cost
        self.assertEqual(p.totals["interrupted"], [a + b for a, b in zip(militia, fletching)])
        audit(w)
        play(w, eg, 40)                                                # past both build times
        self.assertIsNone(w.outcome)
        self.assertEqual((kinds(w, 8), p.techs, w.produced[8, "militia"]),
                         (["barracks", "house", "smith"], [], 0))
        self.assertEqual(w.issue({8: [Order(barracks, "train", item="militia")]})[0][2], "unavailable")
        w.kill(w.units[barracks], 0)
        w.kill(w.units[smith], 0)
        tick(w, eg)
        self.assertEqual(w.counts["interrupted"], 2)                   # never settled twice
        self.assertEqual(p.totals["interrupted"], [a + b for a, b in zip(militia, fletching)])
        audit(w)

    def test_without_settling_an_eliminated_queue_would_spawn_for_a_defeated_seat(self):
        w, eg, barracks, _ = self.frozen_queue_scene()
        tick(w, eg)
        w.players[8].defeated = False                                  # simulate the old behaviour
        w.issue({8: [Order(barracks, "train", item="militia")]})
        w.players[8].defeated = True
        with self.assertRaises(ValueError):
            play(w, eg, 40)

    def test_removal_hook_runs_after_world_bookkeeping(self):
        for resign, eliminated, expect in (("remove", "keep", True), ("kill", "keep", False),
                                           ("kill", "remove", True)):
            with self.subTest(resign=resign, eliminated=eliminated):
                w = world([Slot(3, 1), Slot(8, 2), Slot(6, 2)])
                w.spawn(3, "barracks", (5.5, 5.5))
                w.spawn(6, "barracks", (5.5, 35.5))
                tc = w.spawn(8, "town_center", (40, 30))
                w.spawn(8, "barracks", (50.5, 20.5))
                inside = w.spawn(8, "villager", (37.5, 30))
                w.spawn(6, "house", (20, 20))
                eg = Endgame({"resign": {"mode": resign}, "eliminated": eliminated,
                              "alive": {"units": [], "producers": False, "buildings": ["barracks"]}})
                play(w, eg, 0, {8: [Order(inside, "board", tc)]})
                while not w.units[inside].inside:
                    tick(w, eg)
                seen = []
                w.on_removed = lambda u: seen.append(
                    (u.id, u.id in w.units, w.players[u.owner].pop, w.units[tc].capacity_used
                     if tc in w.units else None))
                eg.resign(w, 8)
                tick(w, eg)
                hooked = [row[0] for row in seen if row[0] in (tc, inside)]
                self.assertEqual(hooked, [inside, tc] if resign == "remove" else [])
                if resign == "remove":
                    self.assertEqual(seen[0], (inside, False, 0, 0))   # pop and seat already freed
                w.kill(w.units[(6 << 32) + 1], 0)                      # 6 keeps only a house
                seen.clear()
                tick(w, eg)
                self.assertEqual(bool(seen), eliminated == "remove")
                audit(w)


class Objectives(unittest.TestCase):
    """Controller-supplied objective sides: ``w.objectives`` and per-tick ``w.goal_sides``."""

    def scene(self, slots=(Slot(3, 1), Slot(5, 1), Slot(8), Slot(12)), **cfg):
        w = world(list(slots), rules=MONUMENTS, limit_s=600)
        for i, s in enumerate(slots):
            w.spawn(s.id, "barracks", (5.5 + 15 * i, 5.5))
        w.objectives = {"relics": 3}
        w.goal_sides = set()
        cfg.setdefault("wonder", {"kinds": ["monument"], "hold_s": 10})
        cfg.setdefault("detail", True)
        return w, Endgame(cfg)

    def test_single_side_wins_and_eliminated_sides_are_excluded(self):
        w, eg = self.scene()
        tick(w, eg)
        w.goal_sides = {1}
        self.assertEqual(eg.standings(w)["goal_sides"], ["team:1"])
        self.assertEqual(tick(w, eg), {"status": "win", "winners": [3, 5], "reason": "objective"})

        w, eg = self.scene()
        w.kill(w.units[(8 << 32) + 1], 0)
        w.goal_sides = {-8}                         # seat 8 falls on this very tick
        self.assertIsNone(tick(w, eg))
        w.goal_sides = {-8, -12}
        self.assertEqual(tick(w, eg)["winners"], [12])

    def test_elimination_still_comes_first(self):
        w, eg = self.scene(slots=(Slot(3), Slot(8)))
        w.kill(w.units[(8 << 32) + 1], 0)
        w.goal_sides = {-8, -3}
        self.assertEqual(tick(w, eg), {"status": "win", "winners": [3], "reason": "conquest"})

    def test_simultaneous_objectives(self):
        for tie, result in (("draw", ("draw", [], [3, 5, 12])), ("continue", None)):
            with self.subTest(tie=tie):
                w, eg = self.scene(objective={"tie": tie})
                w.goal_sides = [1, -12]
                out = tick(w, eg)
                self.assertEqual(out and (out["status"], out["winners"], out["tied"]), result)
                if out:
                    self.assertEqual(out["reason"], "objective")
                else:
                    w.goal_sides = [-12]
                    self.assertEqual(tick(w, eg)["winners"], [12])

    def test_wonder_and_objective_on_the_same_tick(self):
        cases = [({}, {1}, ("draw", [], [3, 5, 8])),
                 ({"objective": {"tie": "continue"}}, {1}, ("draw", [], [3, 5, 8])),
                 ({"wonder": {"kinds": ["monument"], "hold_s": 10, "tie": "continue"}}, {1},
                  ("draw", [], [3, 5, 8])),
                 ({"wonder": {"kinds": ["monument"], "hold_s": 10, "tie": "continue"},
                   "objective": {"tie": "continue"}}, {1}, None),
                 ({}, {-8}, ("win", [8], []))]
        for cfg, goals, result in cases:
            with self.subTest(cfg=cfg, goals=goals):
                w, eg = self.scene(**cfg)
                w.spawn(8, "monument", (50.5, 30.5))
                play(w, eg, 10)
                self.assertEqual(w.tick, 40)
                self.assertIsNone(w.outcome)
                w.goal_sides = goals
                out = tick(w, eg)
                self.assertEqual(out and (out["status"], out["winners"], out.get("tied", [])), result)
                if out:
                    self.assertEqual(out["reason"], "wonder+objective")

    def test_inactive_and_invalid_inputs(self):
        w, eg = self.scene()
        del w.objectives
        w.goal_sides = {1}
        self.assertIsNone(tick(w, eg))              # no objectives attached: ignored
        self.assertFalse(eg.standings(w)["objectives"])
        sandbox = world([Slot(3), Slot(8)], victory="sandbox", limit_s=1)
        sandbox.objectives, sandbox.goal_sides = {}, {-3}
        self.assertEqual(play(sandbox, Endgame({}), 5), {"status": "timeout", "winners": []})
        for goals in ({"team:1"}, {99}, {True}, 5, "1", [[1]], {1: True}):
            with self.subTest(goals=goals):
                w, eg = self.scene()
                w.goal_sides = goals
                with self.assertRaises(ValueError):
                    tick(w, eg)


if __name__ == "__main__":
    unittest.main()
