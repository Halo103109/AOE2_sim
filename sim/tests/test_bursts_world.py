"""World-level acceptance of timed burst segments, using openly synthetic weapons.

Expected ticks and HP are written out by hand from the configured offsets. Every
fight runs through World.issue/step and is checked against real HP.
"""
from __future__ import annotations

from collections import Counter
from math import ceil
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.burst_report import report
from sim.bursts import BurstFlight, BurstShot, Bursts, SCHEMA
from sim.economy import audit
from sim.model import Shot

THREE = [(0, 1, 6), (.3, 2, 4), (.75, 1, 12)]


def rules(**changes):
    """Exact weapons and a harmless 1,000 HP target, all invented for these tests."""
    data = Rules.load().export()
    plain = dict(armor=0, shield=0, bonus={}, accuracy=1, reload=2, windup=0)
    base = dict(knight=dict(plain, attack=10), archer=dict(plain, attack=4, windup=.5),
                villager=dict(hp=1000, armor=0, shield=0))
    for table in (base, changes):
        for kind, row in table.items():
            data["types"][kind].update(row)
    return Rules.from_dict(data)


def weapon(rows=THREE, interrupt="cancel"):
    return dict(source="synthetic test", interrupt=interrupt,
                segments=[dict(at=a, shots=n, attack=d) for a, n, d in rows])


def stream(every, count, attack, interrupt="cancel"):
    return dict(source="synthetic test", interrupt=interrupt,
                stream=dict(every=every, count=count, shots=1, attack=attack))


def world(weapons, *, hz=10, systems=None, table=None, victory="sandbox"):
    settings = {} if weapons is None else dict(bursts=dict(schema=SCHEMA, weapons=weapons))
    return World(Grid.plain(40, 24), [Slot(1, age=3), Slot(2, age=3)], rules=table or rules(),
                 hz=hz, seed=5, victory=victory, systems={**settings, **(systems or {})})


def ok(w, owner, *orders):
    receipts = w.issue({owner: list(orders)})
    assert not any(reason for _, _, reason in receipts), receipts


def attack(w, unit, target):
    owner = w.units[unit].owner
    ok(w, owner, Order(unit, "attack", w.contact_id(owner, target)))


def duel(weapons, *, kind="knight", victim="villager", pos=(10.9, 8), **options):
    w = world(weapons, **options)
    a, b = w.spawn(1, kind, (10, 8)), w.spawn(2, victim, pos)
    attack(w, a, b)
    return w, a, b


def steps(w, n):
    for _ in range(n):
        if w.outcome is None:
            w.step()


def events(w, kind, actor=None):
    return [e for e in w.events if e["event"] == kind and actor in (None, e["actor"])]


def hits(w, actor):
    return [(e["tick"], e["damage"]) for e in events(w, "damage", actor)]


def ends(w):
    return [(e["reason"], e["sent"], e["forfeited"], e["cancelled"]) for e in events(w, "burst_end")]


class BurstWorldTests(unittest.TestCase):
    def reconcile(self, w, *, settled=True):
        """Segments, event counts and the victims' real HP must tell one story."""
        result = report(w.events)
        self.assertEqual(result["issues"], [])
        total = result["totals"]
        tagged = [e for e in events(w, "damage") if "burst" in e]
        self.assertEqual(total["actual"], sum(e["damage"] for e in tagged))
        self.assertEqual(total["shots"], sum(e["shots"] for e in events(w, "fire") if "burst" in e))
        spawned = {e["actor"]: e["hp"] for e in events(w, "spawn")}
        lost = Counter()
        for e in events(w, "damage"):
            lost[e["target"]] += e["damage"]
        for uid, amount in lost.items():
            self.assertAlmostEqual(spawned[uid]-amount, w.units[uid].hp if uid in w.units else 0)
        self.assertEqual(w.counts["damage"], len(events(w, "damage")))
        if settled:
            self.assertEqual((total["in_flight"], w.shots), (0, []))
        audit(w)
        return result

    def test_every_segment_lands_at_its_own_tick_at_4_10_and_20_hz(self):
        # ceil(at * hz) for 0, .3 and .75 s, counted from the release.
        for hz, offsets in ((4, (0, 2, 3)), (10, (0, 3, 8)), (20, (0, 6, 15))):
            for timing in ({}, {"timing": {}}):
                with self.subTest(hz=hz, timing=bool(timing)):
                    w, a, b = duel({"knight": weapon()}, hz=hz, systems=timing)
                    steps(w, 1 + offsets[-1])
                    self.assertEqual(hits(w, a), [(1, 6), (1+offsets[1], 4), (1+offsets[1], 4), (1+offsets[2], 12)])
                    self.assertEqual(w.units[b].hp, 1000-26)
                    self.assertEqual(ends(w), [("complete", 3, 0, 0)])
                    steps(w, 6*hz-w.tick)       # releases at 0, 2 and 4 s
                    self.assertEqual([e["tick"] for e in events(w, "burst", a)], [1, 1+2*hz, 1+4*hz])
                    self.assertEqual(w.units[b].hp, 1000-3*26)
                    self.reconcile(w)

    def test_flying_segments_keep_their_own_launch_and_arrival(self):
        gap = 4.0       # a centre distance reached in 4/7 s; legacy flight uses the edge gap
        for hz in (4, 10, 20):
            for systems, shot in (({}, BurstShot), ({"projectiles": {}}, BurstFlight)):
                with self.subTest(hz=hz, missiles=bool(systems)):
                    w, a, b = duel({"archer": weapon()}, kind="archer", pos=(10+gap, 8), hz=hz, systems=systems)
                    first = 1 + ceil(.5*hz)
                    steps(w, first)
                    self.assertTrue(w.shots and all(type(s) is shot for s in w.shots))
                    offsets = [ceil(x*hz) for x in (0, .3, .75)]
                    steps(w, offsets[-1]+hz)
                    arrival = {e["segment"]: e["tick"] for e in events(w, "damage", a)}
                    if systems:
                        # The missile stops at the target's circle, 0.25 before its centre.
                        flight = ceil((gap-.25)/7*hz)
                    else:
                        flight = ceil((gap-.5)/7*hz)
                    self.assertEqual([e["tick"] for e in events(w, "fire", a)], [first+x for x in offsets])
                    self.assertEqual(arrival, {i: first+x+flight for i, x in enumerate(offsets)})
                    self.assertEqual(w.units[b].hp, 1000-26)
                    self.reconcile(w)

    def test_salvo_segments_and_stream_differ_only_in_time(self):
        plans = dict(salvo=weapon([(0, 8, 3)]), segments=weapon([(0, 3, 3), (.5, 5, 3)]), stream=stream(.25, 8, 3))
        ticks = dict(salvo={1: 8}, segments={1: 3, 3: 5}, stream={i: 1 for i in range(1, 9)})
        for name, cfg in plans.items():
            with self.subTest(plan=name):
                w, a, b = duel({"knight": cfg}, hz=4)
                steps(w, 8)
                self.assertEqual(Counter(t for t, _ in hits(w, a)), ticks[name])
                self.assertEqual(w.units[b].hp, 1000-24)
                steps(w, 8)     # the stream has no gap across the reload
                self.assertEqual(w.units[b].hp, 1000-48)
                self.reconcile(w)
        self.assertEqual([t for t, _ in hits(w, a)], list(range(1, 17)))

    def test_overflow_is_capped_once_and_ends_the_burst(self):
        w, a, b = duel({"knight": weapon()}, table=rules(villager=dict(hp=9, armor=0, shield=0)))
        steps(w, 15)
        self.assertEqual([(e["tick"], e["damage"], e["overkill"], e["hp"]) for e in events(w, "damage")],
                         [(1, 6, 0, 3), (4, 3, 1, 0), (4, 0, 4, 0)])
        self.assertEqual([(e["tick"], e["source"]) for e in events(w, "death", b)], [(4, a)])
        self.assertEqual(ends(w), [("target_gone", 2, 0, 1)])
        self.assertEqual(w.losses[2, "villager"], 1)
        total = self.reconcile(w)["totals"]
        self.assertEqual((total["kills"], total["actual"], total["overkill"]), (1, 9, 5))

    def test_simultaneous_attackers_are_credited_separately(self):
        w = world({"knight": weapon(), "militia": stream(.25, 8, 3)}, hz=4)
        b = w.spawn(2, "villager", (10.9, 8))
        k, m, plain = w.spawn(1, "knight", (10, 8)), w.spawn(1, "militia", (11.6, 8)), w.spawn(1, "scout", (10.9, 7.2))
        for uid in (k, m, plain):
            attack(w, uid, b)
        steps(w, 8)
        by = {uid: sum(d for _, d in hits(w, uid)) for uid in (k, m, plain)}
        self.assertEqual((by[k], by[m]), (26, 24))
        self.assertGreater(by[plain], 0)
        self.assertFalse(any("burst" in e for e in events(w, "damage", plain) + events(w, "fire", plain)))
        self.assertEqual(w.units[b].hp, 1000-sum(by.values()))
        self.assertEqual(self.reconcile(w)["totals"]["actual"], 50)

    def interrupted(self, interrupt, change, *, until=12, **options):
        """Release at tick 1, apply change after tick 2, segments due at 4 and 9."""
        w, a, b = duel({options.get("kind", "knight"): weapon(interrupt=interrupt)}, **options)
        steps(w, 2)
        change(w, a, b)
        steps(w, until-w.tick)
        self.reconcile(w)
        return w, a, b

    def test_stop_and_retarget_follow_the_declared_policy(self):
        def stop(w, a, b):
            ok(w, 1, Order(a, "idle"))

        def retarget(w, a, b):
            attack(w, a, w.spawn(2, "villager", (9.1, 8)))

        for change in (stop, retarget):
            with self.subTest(change=change.__name__):
                w, a, b = self.interrupted("cancel", change)
                self.assertEqual((ends(w), hits(w, a)), ([("order", 1, 0, 2)], [(1, 6)]))
                w, a, b = self.interrupted("commit", change)
                self.assertEqual((ends(w), w.units[b].hp), ([("complete", 3, 0, 0)], 1000-26))
                self.assertEqual({e["target"] for e in events(w, "damage", a)}, {b})
        # The new target only takes a new burst, after the full 2 s reload.
        for interrupt in ("cancel", "commit"):
            w, a, b = self.interrupted(interrupt, retarget, until=40)
            starts = [(e["tick"], e["target"]) for e in events(w, "burst", a)]
            self.assertEqual([t for t, _ in starts], [1, 21])
            self.assertNotEqual(starts[1][1], b)

    def test_leaving_range_cancels_or_forfeits_only_due_segments(self):
        def leave(w, a, b):
            w.units[b].x = 14.0

        for interrupt, end in (("cancel", ("range", 1, 0, 2)), ("commit", ("complete", 1, 2, 0))):
            with self.subTest(interrupt=interrupt):
                w, a, b = duel({"knight": weapon(interrupt=interrupt)})
                steps(w, 2)
                ok(w, 1, Order(a, "guard"))     # does not pursue
                before = ends(w)
                leave(w, a, b)
                steps(w, 10)
                self.assertEqual(before, [("order", 1, 0, 2)] if interrupt == "cancel" else [])
                if interrupt == "commit":
                    self.assertEqual(ends(w), [end])
                    self.assertEqual([(e["tick"], e["segment"], e["shots"], e["reason"])
                                      for e in events(w, "burst_skip")], [(4, 1, 2, "range"), (9, 2, 1, "range")])
                self.assertEqual(w.units[b].hp, 994)
                self.reconcile(w)
        # Without any order: the target steps out, then back before the last segment.
        for interrupt, end, hp in (("cancel", ("range", 1, 0, 2), 994), ("commit", ("complete", 2, 1, 0), 982)):
            with self.subTest(interrupt=interrupt, returning=True):
                w, a, b = duel({"tower": weapon(interrupt=interrupt)}, kind="tower", pos=(15, 8))
                steps(w, 2)
                w.units[b].x = 19.5     # beyond reach 8, within sight 10
                steps(w, 3)
                w.units[b].x = 15.0
                steps(w, 14)
                self.assertEqual((ends(w), w.units[b].hp), ([end], hp))
                self.reconcile(w)

    def test_out_of_sight_stops_segments_that_still_have_range(self):
        table = rules(tower=dict(sight=3, reach=8, accuracy=1, shield=0))
        for interrupt, end in (("cancel", ("sight", 1, 0, 2)), ("commit", ("complete", 1, 2, 0))):
            with self.subTest(interrupt=interrupt):
                w = world({"tower": weapon(interrupt=interrupt)}, table=table)
                a, scout = w.spawn(1, "tower", (10, 8)), w.spawn(1, "scout", (17, 10))
                b = w.spawn(2, "villager", (16, 8))
                attack(w, a, b)
                steps(w, 2)
                w.kill(w.units[scout], 0)
                w.step()        # sight is frozen before each step; tick 3 has none due
                steps(w, 12)
                self.assertEqual((ends(w), w.units[b].hp), ([end], 994))
                self.reconcile(w)

    def test_attacker_death_keeps_only_segments_already_in_flight(self):
        for interrupt in ("cancel", "commit"):
            for systems in ({}, {"projectiles": {}}):
                with self.subTest(interrupt=interrupt, missiles=bool(systems)):
                    w, a, b = duel({"archer": weapon(interrupt=interrupt)}, kind="archer", pos=(14, 8),
                                   systems=systems)
                    steps(w, 9)         # released at 6 and 9, next one is due at 14
                    self.assertEqual(len(w.shots), 3)
                    w.kill(w.units[a], b)
                    self.assertEqual(ends(w), [("attacker_gone", 2, 0, 1)])
                    steps(w, 15)
                    self.assertEqual((w.units[b].hp, w.systems.bursts.state()), (1000-14, {"active": []}))
                    self.reconcile(w)

    def test_attacker_killed_on_a_segment_tick_still_delivers_that_segment(self):
        table = rules(militia=dict(attack=500, reload=2, windup=.3, armor=0, shield=0))
        w = world({"knight": weapon(interrupt="commit")}, table=table)
        a, b = w.spawn(1, "knight", (10, 8)), w.spawn(2, "villager", (10.9, 8))
        killer = w.spawn(2, "militia", (10, 8.9))
        attack(w, a, b)
        attack(w, killer, a)
        steps(w, 12)
        self.assertEqual(events(w, "death", a)[0]["tick"], 4)
        self.assertEqual((hits(w, a), ends(w)), ([(1, 6), (4, 4), (4, 4)], [("attacker_gone", 2, 0, 1)]))
        self.reconcile(w)

    def test_garrison_truce_and_resignation_end_either_policy(self):
        def shelter(w, a, b):
            tower = w.spawn(1, "tower", (8, 8))
            ok(w, 1, Order(a, "board", tower))

        def hide(w, a, b):
            ok(w, 2, Order(b, "board", w.spawn(2, "tower", (12, 8))))

        def truce(w, a, b):
            ok(w, 1, Order(a, "offer_truce", 2))
            w.step()
            ok(w, 2, Order(b, "accept_truce", 1))

        def resign(w, a, b):
            ok(w, 1, Order(a, "resign"))

        systems = {"relations": {"locked_teams": False}, "endgame": {"victory": "last_standing"}}
        for change, kind, reason in ((shelter, "archer", "inside"), (hide, "knight", "target_gone"),
                                     (truce, "knight", "allied"), (resign, "knight", "attacker_gone")):
            with self.subTest(change=change.__name__):
                w, a, b = duel({kind: weapon(interrupt="commit")}, kind=kind, systems=systems)
                steps(w, 7 if kind == "archer" else 2)
                sent = len(events(w, "fire", a))
                self.assertEqual(sent, 1)
                change(w, a, b)
                steps(w, 12)
                self.assertEqual([e[0] for e in ends(w)], [reason])
                self.assertEqual(len(events(w, "fire", a)), ends(w)[0][1])
                self.reconcile(w)

    def test_order_spam_never_beats_the_reload(self):
        """Every command pattern stays within one full burst per 2 s, in both policies."""
        for interrupt in ("cancel", "commit"):
            for timing in ({}, {"timing": {}}):
                w, a, b = duel({"knight": weapon(interrupt=interrupt)}, systems=timing)
                steps(w, 60)
                calm = w.units[b].hp
                self.assertEqual(calm, 1000-3*26)
                for pattern in ("repeat", "blink", "switch"):
                    with self.subTest(interrupt=interrupt, timing=bool(timing), pattern=pattern):
                        w, a, b = duel({"knight": weapon(interrupt=interrupt)}, systems=timing)
                        c = w.spawn(2, "villager", (9.1, 8))
                        for i in range(60):
                            if pattern == "blink":
                                ok(w, 1, Order(a, "idle"))
                            attack(w, a, c if pattern == "switch" and i % 2 else b)
                            w.step()
                        starts = [e["tick"] for e in events(w, "burst", a)]
                        self.assertTrue(all(y-x >= 20 for x, y in zip(starts, starts[1:])), starts)
                        lost = 2000-w.units[b].hp-w.units[c].hp
                        self.assertLessEqual(lost, 1000-calm)
                        if pattern == "repeat" or interrupt == "commit":
                            self.assertEqual(lost, 1000-calm)
                        self.reconcile(w)

    def test_a_shorter_reload_cannot_overlap_the_running_burst(self):
        aura = {"auras": {"effects": [dict(name="haste", source="scout", targets=["knight"], radius=5,
                                           relation="own", reload=.1)]}}
        for timing in ({}, {"timing": {}}):
            with self.subTest(timing=bool(timing)):
                w, a, b = duel({"knight": weapon()}, systems={**aura, **timing})
                w.spawn(1, "scout", (8, 8))
                steps(w, 25)
                # 0.2 s of reload, yet a new burst waits for the last segment 8 ticks later.
                self.assertEqual([e["tick"] for e in events(w, "burst", a)], [1, 9, 17, 25])
                self.assertEqual({e[0] for e in ends(w)}, {"complete"})
                self.reconcile(w)

    def test_rule_segments_read_auras_when_they_leave(self):
        aura = {"auras": {"effects": [dict(name="edge", source="scout", targets=["knight"], radius=2,
                                           relation="own", attack=5)]}}
        w, a, b = duel({"knight": weapon([(0, 1, "rule"), (.3, 1, "rule"), (.6, 1, 7)])}, systems=aura)
        scout = w.spawn(1, "scout", (9, 7))
        steps(w, 2)
        w.units[scout].x = 2.0
        steps(w, 8)
        self.assertEqual(hits(w, a), [(1, 15), (4, 10), (7, 7)])
        self.reconcile(w)

    def test_splash_and_interception_stay_with_their_segment(self):
        blast = {"battlefield": {"weapons": {"archer": dict(radius=1.5, falloff="flat", scale=.5)}}}
        for systems in (blast, {**blast, "projectiles": {}}):
            with self.subTest(missiles="projectiles" in systems):
                w, a, b = duel({"archer": weapon()}, kind="archer", pos=(14, 8), systems=systems)
                near = w.spawn(2, "villager", (14, 9))
                steps(w, 24)
                self.assertEqual((w.units[b].hp, w.units[near].hp), (1000-26, 1000-13))
                rows = self.reconcile(w)["bursts"][0]["segments"]
                self.assertEqual([(r["hit"], r["other_hits"], r["actual"]) for r in rows],
                                 [(1, 1, 9), (2, 2, 12), (1, 1, 18)])
        w, a, b = duel({"archer": weapon()}, kind="archer", pos=(14, 8), systems={"projectiles": {}})
        screen = w.spawn(2, "villager", (12, 8))
        steps(w, 24)
        self.assertEqual((w.units[b].hp, w.units[screen].hp), (1000, 1000-26))
        self.assertEqual([(r["hit"], r["missed"], r["other_hits"]) for r in
                          self.reconcile(w)["bursts"][0]["segments"]], [(0, 1, 1), (0, 2, 2), (0, 1, 1)])

    def test_observed_activity_counts_one_strike_per_burst(self):
        w, a, b = duel({"archer": weapon()}, kind="archer", pos=(14, 8),
                       systems={"projectiles": {}, "incoming": {"threats": "release"}})
        steps(w, 14)
        self.assertEqual(len(events(w, "fire", a)), 3)
        self.assertEqual(w.systems.incoming.runs[2, a], (b, 1))
        self.assertEqual(len(w.observe(2).threats), 1)
        self.assertEqual(w.observe(2).incoming[0][0], 14)

    def test_configured_shots_ignore_garrison_and_other_kinds_keep_it(self):
        w = world({"tower": weapon([(0, 2, 5)])})
        t, c = w.spawn(1, "tower", (10, 8), garrison=4), w.spawn(1, "castle", (10, 16), garrison=4)
        w.spawn(2, "ram", (16, 8)), w.spawn(2, "ram", (16, 16))
        w.step()
        self.assertEqual([e["shots"] for e in events(w, "fire", t)], [2])
        self.assertEqual([e["shots"] for e in events(w, "fire", c)], [5+4//2])

    def test_unlisted_kinds_and_disabled_worlds_are_unchanged(self):
        def fight(weapons, systems):
            w = world(weapons, systems=systems, hz=4)
            for i, kind in enumerate(("knight", "archer", "tower")):
                attack(w, w.spawn(1, kind, (10, 4+4*i)), w.spawn(2, "ram", (12.5 if i else 11, 4+4*i)))
            steps(w, 40)
            return w

        for systems in ({}, {"timing": {}, "projectiles": {}}):
            base, other = fight(None, systems), fight({"militia": stream(.25, 4, 3)}, systems)
            self.assertGreater(base.counts["damage"], 5)
            self.assertEqual(base.events, other.events)
            self.assertEqual({k: v.getstate() for k, v in base.streams.items()},
                             {k: v.getstate() for k, v in other.streams.items()})
            self.assertFalse(any(k.startswith("burst") for k in base.counts))
        w = fight(None, {})
        self.assertIsNone(w.systems)
        self.assertEqual({type(s) for s in w.shots} - {Shot}, set())

    def test_fork_in_the_middle_of_a_burst_is_independent(self):
        w, a, b = duel({"archer": weapon(interrupt="commit")}, kind="archer", pos=(14, 8),
                       systems={"projectiles": {}, "timing": {}}, table=rules(archer=dict(accuracy=.5, attack=4)))
        steps(w, 8)
        self.assertEqual(w.systems.bursts.state()["active"], [[a, 1, "archer", b, 6, 1, 0]])
        before, twin, other = w.checksum(), w.fork(), w.fork()
        other.kill(other.units[a], b)
        steps(other, 30)
        self.assertEqual(w.checksum(), before)
        steps(w, 60)
        steps(twin, 60)
        self.assertEqual((w.checksum(), w.events), (twin.checksum(), twin.events))
        self.assertNotEqual(other.counts["fire"], w.counts["fire"])
        self.reconcile(w, settled=False)


class BurstConfigTests(unittest.TestCase):
    def test_missing_unknown_and_contradictory_settings_are_refused(self):
        good = weapon()
        Bursts(dict(schema=SCHEMA, weapons=dict(knight=good)))
        one = good["segments"][0]
        bad = [dict(good, source=""), {k: v for k, v in good.items() if k != "source"}, dict(good, interrupt="stop"),
               {k: v for k, v in good.items() if k != "interrupt"}, dict(good, stream=stream(.2, 3, 1)["stream"]),
               dict(source="x", interrupt="cancel"), dict(good, extra=1), dict(good, segments=[]), [], None]
        for change in (dict(at=-1), dict(at=True), dict(at=float("nan")), dict(at="0"), dict(at=.1), dict(shots=0),
                       dict(shots=1.5), dict(shots=True), dict(attack=0), dict(attack=-1), dict(attack=None),
                       dict(attack=float("inf")), dict(attack="auto"), dict(splash=1)):
            bad.append(dict(good, segments=[{**one, **change}]))
        bad += [dict(good, segments=[{k: v for k, v in one.items() if k != key}]) for key in one]
        bad.append(dict(good, segments=[one, one]))
        flow = stream(.2, 3, 1)
        for change in (dict(every=0), dict(count=1), dict(count=True), dict(shots=0), dict(attack=0), dict(extra=1)):
            bad.append(dict(flow, stream={**flow["stream"], **change}))
        for row in bad:
            with self.subTest(row=row), self.assertRaises(ValueError):
                Bursts(dict(schema=SCHEMA, weapons=dict(knight=row)))
        for settings in ({}, dict(weapons={}), dict(schema=SCHEMA), dict(schema="sim.bursts.v2", weapons={}),
                         dict(schema=SCHEMA, weapons=[]), dict(schema=SCHEMA, weapons={}, extra=1)):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                Bursts(settings)

    def test_settings_that_the_rules_cannot_honor_are_refused(self):
        for weapons, systems, table in (
                (dict(ghost=weapon()), {}, None), (dict(house=weapon()), {}, None),
                (dict(knight=weapon([(0, 1, 1), (2, 1, 1)])), {}, None),
                (dict(knight=stream(.25, 9, 1)), {}, None),
                (dict(tower=weapon()), {"volley": {"weapons": {"tower": dict(every=1, max_extra=1)}}}, None),
                (dict(knight=weapon()), {}, rules(knight=dict(attacks={"4": 5})))):
            with self.subTest(weapons=weapons), self.assertRaises(ValueError):
                world(weapons, systems=systems, table=table)
        world(dict(knight=weapon([(0, 1, "rule")])), table=rules(knight=dict(attacks={"4": 5})))

    def test_the_report_notices_tampered_evidence(self):
        w, a, b = duel({"knight": weapon()})
        steps(w, 12)
        self.assertTrue(report(w.events)["ok"])
        for kind, change in (("damage", dict(hp=1)), ("damage", dict(segment=9)), ("fire", dict(shots=7)),
                             ("burst_end", dict(sent=1)), ("burst", dict(due=(1, 5, 9)))):
            log = [dict(e) for e in w.events]
            next(e for e in log if e["event"] == kind).update(change)
            with self.subTest(kind=kind, change=change):
                self.assertFalse(report(log)["ok"])
        first = next(i for i, e in enumerate(w.events) if e["event"] == "damage")
        self.assertFalse(report(w.events[:first+1] + w.events[first:])["ok"])


if __name__ == "__main__":
    unittest.main()
