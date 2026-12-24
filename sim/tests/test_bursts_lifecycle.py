"""Whole burst lifecycles, checked step by step against the real World.

Each fight runs through World.issue/step. After every step the ledger, which reads only
events, must agree with World.shots and with the plans that the engine still holds.
"""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.burst_report import report
from sim.bursts import SCHEMA
from sim.economy import audit
from sim.match import Match, openings
from sim.per import host_snapshot
from sim.per.host_catalog import Catalog
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.sources import MappingSource
from sim.session import Session
from sim.tests.test_host_snapshot import evidence
from sim.tests.test_bursts_world import attack, duel, ends, events, hits, ok, rules, steps, weapon, world

PIERCE = {"projectiles": {"default": {"mode": "pierce", "extension": 4}}}
WEAK = dict(villager=dict(hp=9, armor=0, shield=0))
SMALL = [(0, 1, 1), (.3, 1, 1), (.75, 1, 1)]


def physical(w):
    """Shots of burst segments that really are in the world now."""
    return Counter((s.source, s.burst, s.segment) for s in w.shots if hasattr(s, "burst"))


def flying(result):
    return Counter({(b["actor"], b["burst"], r["segment"]): r["in_flight"]
                    for b in result["bursts"] for r in b["segments"] if r["in_flight"]})


def edited(w, kind, change, *, index=0):
    log = [dict(e) for e in w.events]
    [e for e in log if e["event"] == kind][index].update(change)
    return report(log, tick=w.tick)


def without(w, kind):
    return report([e for e in w.events if e["event"] != kind], tick=w.tick)


class LifecycleCase(unittest.TestCase):
    def check(self, w, *, unknown=None):
        """The ledger of this instant against the world it describes."""
        result = report(w.events, tick=w.tick)
        self.assertEqual(result["issues"], [])
        if unknown is None:
            self.assertEqual(result["unknown"], [])
        else:
            self.assertEqual({row["cause"] for row in result["unknown"]} - set(unknown), set())
        self.assertEqual(flying(result), physical(w))
        active = w.systems.bursts.active
        self.assertEqual({(b["actor"], b["burst"]) for b in result["bursts"] if not b["end"]},
                         {(uid, b.number) for uid, b in active.items()})
        for uid, burst in active.items():
            self.assertIn(uid, w.units)
            self.assertIn(burst.target, w.units)
        total = result["totals"]
        self.assertEqual(total["shots"], total["ended"]+total["in_flight"]+total["voided"]+total["unknown"])
        self.assertEqual(total["unknown"], 0)
        audit(w)
        return result

    def play(self, w, n, **options):
        for _ in range(n):
            if w.outcome is None:
                w.step()
                self.check(w, **options)
        return self.check(w, **options)


class FlightTests(LifecycleCase):
    def test_a_piercing_shot_can_have_hit_and_still_fly(self):
        w, a, b = duel({"archer": weapon([(0, 1, 5)])}, kind="archer", pos=(14, 8), systems=PIERCE)
        while not hits(w, a):
            self.play(w, 1)
        due = w.shots[0].due
        row = self.check(w)["bursts"][0]["segments"][0]
        self.assertEqual((w.tick, due, w.units[b].hp), (12, 18, 995))
        self.assertEqual((row["hit"], row["struck"], row["in_flight"], row["ended"]), (1, 1, 1, 0))
        self.assertEqual([(m["contacts"], m["state"]) for m in row["missiles"]], [(1, "in_flight")])
        self.play(w, due-w.tick-1)
        self.assertEqual(self.check(w)["totals"]["in_flight"], 1)
        row = self.play(w, 1)["bursts"][0]["segments"][0]
        self.assertEqual((row["hit"], row["struck"], row["in_flight"], row["ended"]), (1, 1, 0, 1))
        self.assertEqual([e["tick"] for e in events(w, "flight_end")], [due])

    def test_salvos_in_every_flight_mode_follow_the_real_shots(self):
        table = rules(archer=dict(accuracy=.5, attack=4))
        modes = dict(plain={}, line={"projectiles": {}}, ground={"projectiles": {"default": {"mode": "ground"}}},
                     pierce=PIERCE)
        for hz in (4, 10, 20):
            for name, systems in modes.items():
                with self.subTest(hz=hz, mode=name):
                    w, a, b = duel({"archer": weapon([(0, 3, 5), (.3, 2, "rule"), (.75, 4, 3)])}, kind="archer",
                                   pos=(14, 8), hz=hz, systems=systems, table=table)
                    w.spawn(2, "villager", (13, 8.4)), w.spawn(2, "villager", (15, 8))
                    total = self.play(w, 4*hz)["totals"]
                    self.assertTrue(total["hit"] and total["missed"])
                    if name == "pierce":
                        self.assertGreater(total["other_hits"], 0)

    def test_cleared_seats_take_their_shots_with_them(self):
        """Clearing voids shots without an event for each. They neither fly nor land."""
        for mode in ("remove", "kill"):
            for systems in ({}, {"projectiles": {}}):
                for leaver in ("attacker", "target"):
                    with self.subTest(mode=mode, missiles=bool(systems), leaver=leaver):
                        w = World(Grid.plain(40, 24), [Slot(k, age=3) for k in (1, 2, 3)], rules=rules(), hz=10,
                                  victory="last_standing", systems={
                                      "bursts": dict(schema=SCHEMA, weapons={"archer": weapon()}),
                                      "endgame": {"resign": {"mode": mode}}, **systems})
                        a, b = w.spawn(1, "archer", (10, 8)), w.spawn(2, "villager", (14, 8))
                        c, d = w.spawn(3, "archer", (10, 14)), w.spawn(2, "villager", (14, 14))
                        attack(w, a, b)
                        self.play(w, 9)
                        self.assertEqual(sum(physical(w).values()), 3)
                        ok(w, *((1, Order(a, "resign")) if leaver == "attacker" else (2, Order(d, "resign"))))
                        total = self.play(w, 12)["totals"]
                        self.assertEqual((total["voided"], total["ended"], total["open"]), (3, 0, 0))

    def test_missing_evidence_is_unknown_and_never_in_flight(self):
        w, a, b = duel({"archer": weapon([(0, 1, 5)])}, kind="archer", pos=(14, 8), systems=PIERCE)
        self.play(w, 20)
        for kind in ("flight_end", "launch"):
            with self.subTest(removed=kind):
                result = without(w, kind)
                self.assertFalse(result["complete"])
                self.assertEqual((result["totals"]["in_flight"], result["totals"]["unknown"]), (0, 1))
        self.assertFalse(without(w, "damage")["ok"])        # its impact is still on record
        for kind, change in (("impact", dict(damage=6)), ("impact", dict(result="miss")),
                             ("flight_end", dict(contacts=2)), ("launch", dict(tick=5))):
            with self.subTest(kind=kind, change=change):
                self.assertFalse(edited(w, kind, change)["ok"])
        w, a, b = duel({"archer": weapon([(0, 2, 5)])}, kind="archer", pos=(14, 8))
        self.play(w, 24)
        result = without(w, "damage")
        self.assertEqual((result["totals"]["in_flight"], result["totals"]["unknown"]), (0, 2))

    def test_random_fights_agree_with_the_world_at_every_step(self):
        seen = Counter()
        for seed in range(24):
            rng = Random(seed)
            mode = rng.choice(["plain", "line", "ground", "pierce"])
            systems = {} if mode == "plain" else {"projectiles": {"default": {"mode": mode}}}
            if mode != "pierce" and rng.random() < .5:
                systems["battlefield"] = {"weapons": {"archer": {"radius": 1.2, "falloff": "linear"}}}
            systems["endgame"] = {"eliminated": rng.choice(["keep", "remove", "kill"]),
                                  "await_shots": rng.random() < .5}
            table = rules(archer=dict(accuracy=.7, attack=6, hp=30), knight=dict(hp=60, attack=10),
                          villager=dict(hp=40))
            w = world({"archer": weapon([(0, 2, "rule"), (.3, 1, 7), (.75, 2, 5)], rng.choice(["cancel", "commit"])),
                       "knight": weapon([(0, 1, 4), (.5, 2, 6)], rng.choice(["cancel", "commit"]))},
                      hz=rng.choice([4, 10, 20]), systems=systems, table=table, victory="last_standing")
            for owner in (1, 2):
                for i in range(4):
                    w.spawn(owner, rng.choice(["archer", "knight", "villager"]), (8+3.5*owner, 6+2*i))
            with self.subTest(seed=seed, mode=mode):
                for _ in range(60):
                    if w.outcome:
                        break
                    u = rng.choice(list(w.units.values()))
                    if rng.random() < .3:
                        ok(w, u.owner, Order(u.id, rng.choice(["idle", "guard"])))
                    elif not w.players[u.owner].defeated:
                        ok(w, u.owner, Order(u.id, "assault", point=(12+rng.random(), 9)))
                    w.step()
                    result = self.check(w)
                seen.update({b["end"]: 1 for b in result["bursts"]}, **{k: result["totals"][k] for k in
                                                                         ("hit", "missed", "ended", "voided")})
                seen["ended_match"] += bool(w.outcome)
                seen["final_flight"] += bool(w.outcome) and result["totals"]["in_flight"]
        for key in ("complete", "order", "target_gone", "attacker_gone", "hit", "missed", "ended_match"):
            self.assertGreater(seen[key], 0, key)


class HealthTests(LifecycleCase):
    """A house under three one-point hits while a villager works on it."""

    def site(self, repair):
        w = World(Grid.plain(40, 24), [Slot(1, age=3), Slot(2, age=3, stock=(1000,)*4)], hz=10, seed=5,
                  rules=rules(house=dict(hp=550, armor=0, shield=0, seconds=25)),
                  systems={"bursts": dict(schema=SCHEMA, weapons={"knight": weapon(SMALL)}), "construction": {}})
        builder = w.spawn(2, "villager", (12, 11.6))
        if repair:
            house = w.spawn(2, "house", (12, 10), hp=80)
            ok(w, 2, Order(builder, "repair", house))
        else:
            ok(w, 2, Order(builder, "build", point=(12, 10), item="house"))
            house = max(uid for uid, u in w.units.items() if u.kind == "house")
        knight = w.spawn(1, "knight", (10.4, 10))
        self.play(w, 2, unknown=())
        attack(w, knight, house)
        return w, knight, house

    def test_work_between_hits_is_unknown_not_a_contradiction(self):
        for repair, cause, gain in ((True, "repair", 1.25), (False, "construction", 549/250)):
            with self.subTest(cause=cause):
                w, a, house = self.site(repair)
                start = 80 if repair else 1
                result = self.play(w, 9, unknown=[cause])
                hp = [e["hp"] for e in events(w, "damage")]
                self.assertEqual([e["tick"] for e in events(w, "damage")], [3, 6, 11])
                for value, tick, n in zip(hp, (3, 6, 11), (1, 2, 3)):
                    self.assertAlmostEqual(value, start+tick*gain-n, places=5)
                self.assertFalse(result["complete"])
                self.assertEqual([row["tick"] for row in result["unknown"]], [3, 6, 11])
                self.assertEqual(result["totals"]["actual"], 3)
                # Work never lowers HP, so a loss beyond the damage is still proven wrong.
                self.assertFalse(edited(w, "damage", dict(hp=hp[1]-9), index=1)["ok"])
                # Without the record of the work there is nothing left to excuse the rise.
                log = [e for e in w.events if not (e["event"] == "accepted" and e["verb"] == "repair")]
                self.assertEqual(report(log)["ok"], not repair)

    def test_hits_of_one_tick_are_strict_even_during_repair(self):
        w, a, house = self.site(True)
        w.systems.bursts.weapons["knight"] = type(w.systems.bursts.weapons["knight"]).parse(
            "knight", weapon([(0, 2, 1), (.3, 2, 1)]))
        self.play(w, 6, unknown=["repair"])
        self.assertEqual([e["tick"] for e in events(w, "damage")], [3, 3, 6, 6])
        second = events(w, "damage")[3]
        for change in (dict(hp=second["hp"]+1), dict(damage=.5), dict(hp=second["hp"]-1)):
            with self.subTest(change=change):
                self.assertFalse(edited(w, "damage", change, index=3)["ok"])

    def test_the_chain_is_strict_again_once_the_work_is_over(self):
        w, a, house = self.site(True)
        worker = next(uid for uid, u in w.units.items() if u.kind == "villager")
        self.play(w, 1, unknown=["repair"])
        ok(w, 2, Order(worker, "idle"))
        self.play(w, 10, unknown=["repair"])
        self.assertEqual([row["tick"] for row in report(w.events)["unknown"]], [3])
        last = events(w, "damage")[-1]["hp"]
        self.assertFalse(edited(w, "damage", dict(hp=last+1), index=2)["ok"])

    def test_healing_events_keep_the_chain_complete(self):
        aura = {"auras": {"effects": [dict(name="mend", source="scout", targets=["villager"], radius=6,
                                           relation="own", regen=5)]}}
        w, a, b = duel({"knight": weapon()}, systems=aura)
        w.spawn(2, "scout", (13, 8))
        result = self.play(w, 30)
        self.assertTrue(events(w, "regen") and result["complete"])
        self.assertFalse(edited(w, "regen", dict(amount=3), index=5)["ok"])

    def test_kills_and_overflow_are_strict(self):
        w, a, b = duel({"knight": weapon()}, table=rules(**WEAK))
        self.play(w, 6)
        self.assertEqual(self.check(w)["totals"]["kills"], 1)
        self.assertFalse(without(w, "death")["ok"])
        for kind, change, index in (("death", dict(source=b), 0), ("damage", dict(overkill=2), 0),
                                    ("damage", dict(damage=2), 1), ("damage", dict(tick=9), 2)):
            with self.subTest(kind=kind, change=change):
                self.assertFalse(edited(w, kind, change, index=index)["ok"])


def hold(game, ticks=1):
    game.step({k: [] for k in game.required}, ticks=ticks)


def upgrade_rules():
    """'heavy' uses paired classes, 'veteran' does not. Both replace a knight for one food."""
    data = rules().export()
    knight = data["types"]["knight"]
    data["types"]["heavy"] = {**knight, "attack": 30, "attacks": {"4": 30}}
    data["types"]["veteran"] = {**knight, "attack": 30}
    data["types"]["villager"]["armors"] = {"4": 0}
    for name, kind in (("pair", "heavy"), ("drill", "veteran")):
        data["techs"][name] = dict(producer="stable", age=3, seconds=.3, cost=[1, 0, 0, 0], convert=["knight", kind])
    return Rules.from_dict(data)


def upgrade_scenario(attacks, tech="pair", interrupt="cancel", **systems):
    rows = [(at, 1, value) for at, value in zip((0, .3, .75), attacks)]
    return dict(schema="sim.scenario.v1", map=dict(width=40, height=24), seed=5, hz=10, limit_s=60,
                slots=[dict(id=1, age=3, stock=[1, 0, 0, 0]), dict(id=2, age=3)],
                units=[dict(label="stable", kind="stable", owner=1, pos=[5.5, 16.5]),
                       dict(label="a", kind="knight", owner=1, pos=[10, 8]),
                       dict(label="b", kind="villager", owner=2, pos=[10.9, 8])],
                orders=[dict(owner=1, actor="a", verb="attack", target="b"),
                        dict(owner=1, actor="stable", verb="research", item=tech)],
                systems={"bursts": dict(schema=SCHEMA, weapons={"knight": weapon(rows, interrupt)}), **systems})


class UpgradeTests(LifecycleCase):
    def upgraded(self, attacks, tech="pair", interrupt="cancel", **systems):
        game = Session.scenario(upgrade_scenario(attacks, tech, interrupt, **systems), rules=upgrade_rules())
        for _ in range(12):
            hold(game)
            self.check(game._world)
        w = game._world
        self.assertEqual([e["tick"] for e in events(w, "researched")], [3])
        self.assertEqual(w.players[1].stock[0], 0)
        a = next(u for u in w.units.values() if u.kind in ("heavy", "veteran"))
        return game, w, a

    def test_a_fixed_plan_ends_when_its_unit_gains_paired_classes(self):
        haste = {"auras": {"effects": [dict(name="edge", source="villager", targets=["heavy", "knight"], radius=5,
                                            relation="enemy", attack=1)]}}
        for interrupt in ("cancel", "commit"):
            for systems in ({}, {"timing": {}}, haste):
                with self.subTest(interrupt=interrupt, systems=list(systems)):
                    game, w, a = self.upgraded((3, 3, 3), interrupt=interrupt, **systems)
                    self.assertEqual(hits(w, a.id), [(1, 3)])
                    self.assertEqual([(e["tick"], *row) for e, row in zip(events(w, "burst_end"), ends(w))],
                                     [(3, "paired_attacks", 1, 0, 2)])
                    self.assertEqual(report(w.events)["bursts"][0]["upgrades"],
                                     [dict(tick=3, item="pair", kind="heavy", next=1)])
                    # The interruption neither refunds nor shortens the reload of 2 s.
                    hold(game, 9)
                    w = game._world
                    self.assertEqual([t for t, _ in hits(w, a.id)], [1, 21])
                    self.assertNotIn("burst", events(w, "damage")[-1])

    def test_ordinary_and_rule_upgrades_keep_the_plan(self):
        for attacks, tech, interrupt, damage in (
                ((3, 3, 3), "drill", "cancel", (3, 3, 3)), ((3, 3, 3), "drill", "commit", (3, 3, 3)),
                (("rule",)*3, "pair", "cancel", (10, 30, 30)), (("rule",)*3, "drill", "commit", (10, 30, 30)),
                ((3, "rule", "rule"), "pair", "cancel", (3, 30, 30))):    # the fixed one has left already
            with self.subTest(attacks=attacks, tech=tech):
                _, w, a = self.upgraded(attacks, tech, interrupt)
                self.assertEqual(hits(w, a.id), list(zip((1, 4, 9), damage)))
                self.assertEqual(ends(w), [("complete", 3, 0, 0)])
                self.assertEqual([(e["tick"], e["item"], e["next"]) for e in events(w, "burst_upgrade")],
                                 [(3, tech, 1)])

    def test_unrelated_research_leaves_no_trace_on_the_plan(self):
        w = World(Grid.plain(40, 24), [Slot(1, age=3), Slot(2, age=3, stock=(1, 0, 0, 0))], rules=upgrade_rules(),
                  hz=10, systems={"bursts": dict(schema=SCHEMA, weapons={"knight": weapon()})})
        stable, a, b = w.spawn(2, "stable", (5.5, 16.5)), w.spawn(1, "knight", (10, 8)), w.spawn(2, "villager", (10.9, 8))
        attack(w, a, b)
        ok(w, 2, Order(stable, "research", item="pair"))
        self.play(w, 12)
        self.assertTrue(events(w, "researched"))
        self.assertEqual((events(w, "burst_upgrade"), ends(w)), ([], [("complete", 3, 0, 0)]))

    def test_every_save_around_the_upgrade_continues_identically(self):
        for attacks in ((3, 3, 3), ("rule",)*3):
            game = Session.scenario(upgrade_scenario(attacks), rules=upgrade_rules())
            saves = [game.dumps()]
            for _ in range(24):
                hold(game)
                saves.append(game.dumps())
            for tick in (1, 2, 3, 4, 9):
                with self.subTest(attacks=attacks, tick=tick):
                    copy = Session.loads(saves[tick])
                    for _ in range(24-tick):
                        hold(copy)
                    self.assertEqual((copy.dumps(), copy.referee_events()), (saves[-1], game.referee_events()))

    def test_snapshots_restore_pending_and_finished_research(self):
        """A manual seat really pays for the research; the other seat runs a script."""
        package = Package(MappingSource({"self.per": b"(defrule (true) => (do-nothing))"}), "self.per")
        for attack_value, reason in ((3, "paired_attacks"), ("rule", "complete")):
            book = openings()
            book["start"] = [*book["start"], ["stable", -5.5, 5.5], ["knight", 10, 0]]
            book["systems"] = {**upgrade_scenario((attack_value,)*3)["systems"], "endgame": {}}
            root = ScriptMatch(Match(spacing=25, limit_s=600, hz=10, interval=1, ages=(3, 3)), {2: package},
                               humans=(1,), catalog=Catalog(upgrade_rules()), book=book, seed=3,
                               schedule=Schedule(allow_approximate=True))
            match = root.fork()
            view = match.observe(1)
            mine = {u.kind: u.id for u in view.own}
            foe = next(c.id for c in view.visible if c.kind == "knight")
            match.step({1: [Order(mine["knight"], "attack", foe)]}, ticks=1)
            while not match._game._world.systems.bursts.active:
                match.step({1: []}, ticks=1)
            match.step({1: [Order(mine["stable"], "research", item="pair")]}, ticks=1)
            saves = []
            for _ in range(14):
                w = match._game._world
                saves.append((host_snapshot.dumps(match), evidence(match), bool(w.players[1].techs),
                              w.systems.bursts.state()["active"]))
                match.step({1: []}, ticks=1)
            final, w = evidence(match), match._game._world
            self.assertEqual(report(w.events, tick=w.tick)["issues"], [])
            self.assertEqual([e["reason"] for e in events(w, "burst_end", mine["knight"])], [reason])
            self.assertTrue(any(plan and not done for _, _, done, plan in saves))       # research still pending
            self.assertTrue(any(done and bool(plan) == (reason == "complete") for _, _, done, plan in saves))
            for index in (0, 1, 2, 3, 6):
                with self.subTest(attack=attack_value, index=index):
                    copy = host_snapshot.loads(root, saves[index][0])
                    self.assertEqual(evidence(copy), saves[index][1])
                    for _ in range(14-index):
                        copy.step({1: []}, ticks=1)
                    self.assertEqual(evidence(copy), final)


class EndingTests(LifecycleCase):
    def test_a_decided_match_leaves_no_plan_behind(self):
        for interrupt in ("cancel", "commit"):
            for victory in ("last_standing", "conquest"):
                for systems in ({}, {"endgame": {}}):
                    with self.subTest(interrupt=interrupt, victory=victory, endgame=bool(systems)):
                        w, a, b = duel({"knight": weapon(interrupt=interrupt)}, table=rules(**WEAK),
                                       victory=victory, systems=systems)
                        result = self.play(w, 40)
                        self.assertEqual((w.tick, w.outcome), (4, {"status": "win", "winners": [1]}))
                        self.assertEqual(w.systems.bursts.state(), {"active": []})
                        self.assertEqual(ends(w), [("target_gone", 2, 0, 1)])
                        self.assertEqual([(e["tick"], e["target"]) for e in events(w, "burst_end")], [(4, b)])
                        self.assertEqual((result["totals"]["open"], result["totals"]["pending"]), (0, 0))
                        self.assertEqual(result["outcome"], dict(tick=4, status="win"))
                        # The same fight in a sandbox ends its plan in the same tick and goes on.
                        free, *_ = duel({"knight": weapon(interrupt=interrupt)}, table=rules(**WEAK))
                        self.play(free, 12)
                        self.assertEqual((free.tick, free.outcome), (12, None))
                        self.assertEqual(events(free, "burst_end"), events(w, "burst_end"))
                        self.assertEqual(events(free, "damage"), events(w, "damage"))

    def test_plans_against_surviving_targets_end_with_the_match(self):
        """Conquest is decided by another unit while a house is still under fire."""
        for interrupt in ("cancel", "commit"):
            for systems in ({}, {"endgame": {}}):
                with self.subTest(interrupt=interrupt, endgame=bool(systems)):
                    w = world({"knight": weapon(SMALL, interrupt)}, victory="conquest", systems=systems,
                              table=rules(**WEAK))
                    a, house = w.spawn(1, "knight", (10.4, 10)), w.spawn(2, "house", (12, 10))
                    b, last = w.spawn(1, "militia", (20, 10)), w.spawn(2, "villager", (20.8, 10), hp=1)
                    attack(w, a, house)
                    attack(w, b, last)
                    self.play(w, 60)
                    self.assertEqual(w.outcome["status"], "win")
                    self.assertIn(house, w.units)
                    names = [e["event"] for e in w.events]
                    self.assertLess(names.index("ended"), len(names)-1-names[::-1].index("burst_end"))
                    end = events(w, "burst_end")[-1]
                    self.assertEqual((end["reason"], end["tick"]), ("match_ended", w.tick))
                    self.assertGreater(end["cancelled"], 0)

    def test_shots_already_flying_survive_a_result_that_does_not_wait(self):
        w = world({"archer": weapon([(0, 1, 9), (.1, 2, 9), (.2, 1, 9), (1.5, 1, 9)])}, victory="last_standing",
                  systems={"projectiles": {}, "endgame": {"await_shots": False}}, table=rules(**WEAK))
        a, b = w.spawn(1, "archer", (10, 8)), w.spawn(2, "villager", (14, 8))
        attack(w, a, b)
        total = self.play(w, 60)["totals"]
        self.assertEqual(w.outcome["status"], "win")
        self.assertEqual((len(w.shots), total["in_flight"], total["ended"], total["open"]), (3, 3, 1, 0))
        self.assertEqual(ends(w), [("target_gone", 3, 0, 1)])

    def test_mutual_destruction_closes_both_plans(self):
        table = rules(knight=dict(hp=9, attack=10))
        w = world({"knight": weapon([(0, 1, 5), (.3, 1, 5), (.75, 1, 5)])}, victory="last_standing", table=table)
        a, b = w.spawn(1, "knight", (10, 8)), w.spawn(2, "knight", (10.9, 8))
        attack(w, a, b)
        attack(w, b, a)
        self.play(w, 20)
        self.assertEqual((w.tick, w.outcome["status"], w.units), (4, "draw", {}))
        self.assertEqual({row[1:] for row in ends(w)}, {(2, 0, 1)})
        self.assertEqual(len(ends(w)), 2)

    def test_a_time_cut_stays_open_and_a_time_result_does_not(self):
        for tiebreak, status, victory in (("timeout", "timeout", "sandbox"), ("timeout", "timeout", "conquest"),
                                          ("draw", "draw", "conquest"), ("score", "win", "conquest")):
            with self.subTest(tiebreak=tiebreak, victory=victory):
                w, a, b = duel({"knight": weapon()}, systems={
                    "endgame": {"victory": victory, "time": {"limit_s": .5, "tiebreak": tiebreak}}})
                result = self.play(w, 20)
                self.assertEqual((w.tick, w.outcome["status"]), (5, status))
                burst = result["bursts"][0]
                states = [r["status"] for r in burst["segments"]]
                if status == "timeout":
                    self.assertEqual((burst["end"], states), (None, ["sent", "sent", "pending"]))
                    self.assertEqual((result["totals"]["open"], result["totals"]["pending"]), (1, 1))
                else:
                    self.assertEqual((burst["end"], states), ("match_ended", ["sent", "sent", "cancelled"]))
        log = [e for e in w.events if e["event"] != "burst_end"]
        self.assertTrue(any("outlived" in x for x in report(log)["issues"]))
        log = [e for e in w.events if e["event"] not in ("burst_end", "ended") and e.get("segment") != 1]
        self.assertTrue(any("neither sent nor skipped" in x for x in report(log+[w.events[-1] | {
            "event": "ended", "status": "timeout"}])["issues"]))

    def test_finished_matches_save_and_replay_with_their_endings(self):
        for victory in ("last_standing", "conquest"):
            config = upgrade_scenario((6, 4, 12), endgame={})
            config.update(victory=victory)
            config["units"][2]["hp"] = 9
            game = Session.scenario(config, rules=upgrade_rules())
            while game._world.outcome is None:
                hold(game)
            with self.subTest(victory=victory), TemporaryDirectory() as folder:
                path = Path(folder) / "over.json"
                game.save(path)
                copy = Session.load(path, expected=game.checksum)
                self.assertEqual(copy.referee_events(), game.referee_events())
                self.assertEqual(copy._world.systems.bursts.state(), {"active": []})
                self.assertEqual(json.loads(json.dumps(report(copy.referee_events()))),
                                 json.loads(json.dumps(report(game.referee_events()))))


if __name__ == "__main__":
    unittest.main()
