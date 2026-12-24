"""Logs that open late, and seats that are out while their buildings still stand.

A window is a real World log without its beginning. It must never invent a contradiction,
never claim to be complete, and still notice whatever the remaining events disprove.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest

from sim import Grid, Order, Slot, World
from sim.burst_report import report
from sim.bursts import SCHEMA
from sim.session import Session
from sim.tests.test_bursts_lifecycle import LifecycleCase, PIERCE, SMALL, WEAK, flying, physical
from sim.tests.test_bursts_world import attack, duel, ends, events, hits, ok, rules, steps, weapon, world


def since(w, tick):
    return [e for e in w.events if e["tick"] >= tick]


def gaps(result, kind):
    return [row for row in result["unknown"] if row["kind"] == kind]


def changed(log, kind, change, *, index=0):
    log = [dict(e) for e in log]
    [e for e in log if e["event"] == kind][index].update(change)
    return report(log)


class WindowTests(LifecycleCase):
    def test_every_real_damage_is_there_but_the_birth_is_not(self):
        """The reviewed case: from tick 1 on, only the target's first HP has no proof."""
        w, a, b = duel({"knight": weapon()})
        self.play(w, 9)
        whole, log = self.check(w), since(w, 1)
        self.assertTrue(whole["ok"] and whole["complete"])
        for tick in (8, 9):
            result = report(log, tick=tick)
            self.assertTrue(result["ok"])
            self.assertFalse(result["complete"])
        self.assertEqual(gaps(result, "hp"), [dict(tick=1, kind="hp", unit=b, change=None, cause="history")])
        self.assertEqual([row["unit"] for row in gaps(result, "unit")], [a])
        self.assertEqual(gaps(result, "window"), [dict(tick=1, kind="window", cause="history")])
        self.assertEqual({row["cause"] for row in result["unknown"]}, {"history"})
        self.assertEqual(result["bursts"], whole["bursts"])
        self.assertEqual(result["totals"], whole["totals"])

    def test_a_window_still_proves_what_it_can(self):
        w, a, b = duel({"knight": weapon()}, table=rules(villager=dict(hp=20, armor=0, shield=0)))
        self.play(w, 9)
        log = since(w, 1)
        self.assertEqual([(e["tick"], e["damage"], e["hp"]) for e in events(w, "damage")],
                         [(1, 6, 14), (4, 4, 10), (4, 4, 6), (9, 6, 0)])
        self.assertTrue(report(log)["ok"])
        for kind, index, change in (
                ("damage", 1, dict(hp=9)), ("damage", 2, dict(hp=7)), ("damage", 2, dict(damage=3)),
                ("damage", 3, dict(overkill=-1)), ("damage", 2, dict(overkill=1)), ("death", 0, dict(source=b)),
                ("fire", 1, dict(shots=3)), ("burst_end", 0, dict(sent=2)), ("damage", 1, dict(segment=7))):
            with self.subTest(kind=kind, index=index, change=change):
                self.assertFalse(changed(log, kind, change, index=index)["ok"])
        self.assertFalse(report([e for e in log if e["event"] != "death"])["ok"])

    def test_a_birth_inside_the_window_proves_its_own_chain(self):
        w, a, b = duel({"knight": weapon()})
        self.play(w, 4)
        c, d = w.spawn(1, "knight", (20, 8)), w.spawn(2, "villager", (20.9, 8))
        attack(w, c, d)
        self.play(w, 9)
        result = report(since(w, 4), tick=w.tick)
        self.assertEqual(result["issues"], [])
        self.assertEqual([row["unit"] for row in gaps(result, "hp")], [b])
        self.assertEqual({row["unit"] for row in gaps(result, "unit")}, {a})
        # From the birth on, everything about the new pair is known, except that the log is a window.
        born = next(i for i, e in enumerate(w.events) if e["event"] == "spawn" and e["actor"] == c)
        log = [e for e in w.events[born:] if e["actor"] != a]
        self.assertEqual([row["kind"] for row in report(log)["unknown"]], ["window"])
        self.assertFalse(changed(log, "damage", dict(hp=1000))["ok"])

    def test_lost_births_of_tick_zero_are_told_unit_by_unit(self):
        w, a, b = duel({"knight": weapon()})
        self.play(w, 9)
        self.assertEqual([e["actor"] for e in w.events[:2]], [a, b])
        self.assertEqual([row["kind"] for row in report(w.events[1:])["unknown"]], ["unit"])
        self.assertEqual([row["kind"] for row in report(w.events[2:])["unknown"]], ["window", "hp", "unit"])

    def test_steps_without_any_event_prove_nothing(self):
        self.assertTrue(report([])["complete"])
        self.assertTrue(report([], tick=0)["complete"])
        self.assertEqual(report([], tick=5)["unknown"], [dict(tick=None, kind="window", cause="history")])

    def test_a_cut_between_segments_keeps_the_rest_of_the_plan(self):
        for interrupt in ("cancel", "commit"):
            with self.subTest(interrupt=interrupt):
                w, a, b = duel({"knight": weapon(interrupt=interrupt)})
                self.play(w, 4)
                open_plan = report(since(w, 2), tick=4)
                self.assertEqual((open_plan["issues"], open_plan["totals"]["open"]), ([], 1))
                self.play(w, 5)
                log = since(w, 2)
                result = report(log)
                self.assertEqual((result["ok"], result["complete"]), (True, False))
                burst, = result["bursts"]
                self.assertEqual((burst["announced"], burst["target"], burst["weapon"], burst["end"]),
                                 (False, b, None, "complete"))
                self.assertEqual([(r["segment"], r["status"], r["due_tick"], r["fire_tick"], r["hit"], r["actual"])
                                  for r in burst["segments"]],
                                 [(1, "sent", None, 4, 2, 8), (2, "sent", None, 9, 1, 12)])
                self.assertEqual([(row["unit"], row["burst"]) for row in gaps(result, "burst")], [(a, 1)])
                for kind, index, change in (
                        ("fire", 1, dict(segment=1)), ("fire", 1, dict(segment=3)), ("fire", 1, dict(target=a)),
                        ("fire", 1, dict(burst=9)), ("damage", 0, dict(segment=2)), ("burst_end", 0, dict(sent=1)),
                        ("burst_end", 0, dict(burst=9)), ("damage", 1, dict(hp=1))):
                    with self.subTest(kind=kind, index=index, change=change):
                        self.assertFalse(changed(log, kind, change, index=index)["ok"])
                self.assertFalse(report(log+[dict(log[0], tick=12)])["ok"])     # fired after its end

    def test_only_an_older_burst_can_lack_its_announcement(self):
        w, a, b = duel({"knight": weapon()})
        self.play(w, 24)
        self.assertEqual([e["tick"] for e in events(w, "burst")], [1, 21])
        for tick in (0, 2):     # the second burst began in either log, so its record must be there
            log = [e for e in since(w, tick) if not (e["event"] == "burst" and e["tick"] == 21)]
            with self.subTest(tick=tick):
                self.assertFalse(report(log)["ok"])
        # Without the end of the older plan, the younger one overlaps it.
        log = [e for e in since(w, 2) if not (e["event"] == "burst_end" and e["tick"] == 9)]
        self.assertTrue(any("never ended" in x for x in report(log)["issues"]))

    def test_shots_that_were_already_flying_are_unknown(self):
        for name, systems in (("plain", {}), ("line", {"projectiles": {}}), ("pierce", PIERCE)):
            with self.subTest(mode=name):
                w, a, b = duel({"archer": weapon([(0, 2, 5)])}, kind="archer", pos=(14, 8), systems=systems)
                while not w.shots:
                    w.step()
                cut = w.tick+1
                w.step()
                silent = report(since(w, cut), tick=w.tick)
                self.assertEqual((len(w.shots), silent["ok"], silent["complete"]), (2, True, False))
                self.assertEqual(silent["totals"]["in_flight"], 0)      # not evidenced, so not claimed
                while w.shots:
                    w.step()
                result = report(since(w, cut), tick=w.tick)
                self.assertEqual((result["issues"], result["complete"]), ([], False))
                burst, = result["bursts"]
                row, = burst["segments"]
                self.assertEqual((burst["end"], burst["target"], row["status"], row["shots"], row["hit"]),
                                 ("unknown", b, "earlier", None, 2))
                self.assertEqual((result["totals"]["actual"], result["totals"]["open"]), (10, 0))
                self.assertEqual(gaps(result, "shots")[0]["cause"], "history")
                self.assertEqual(len({row["missile"] for row in gaps(result, "missile")}), 2 if systems else 0)

    def test_every_cut_of_random_fights_is_free_of_false_alarms(self):
        seen = Counter()
        for seed in range(8):
            rng = Random(seed)
            mode = ("plain", "line", "ground", "pierce")[seed % 4]
            systems = {} if mode == "plain" else {"projectiles": {"default": {"mode": mode}}}
            if mode != "pierce" and seed > 3:
                systems["battlefield"] = {"weapons": {"archer": {"radius": 1.2, "falloff": "linear"}}}
            systems["endgame"] = {"eliminated": rng.choice(["keep", "remove", "kill"])}
            table = rules(archer=dict(accuracy=.7, attack=6, hp=30), knight=dict(hp=60), villager=dict(hp=40))
            w = world({"archer": weapon([(0, 2, "rule"), (.3, 1, 7), (.75, 2, 5)], rng.choice(["cancel", "commit"])),
                       "knight": weapon([(0, 1, 4), (.5, 2, 6)])}, hz=(4, 10, 20)[seed % 3], systems=systems,
                      table=table, victory="last_standing")
            for owner in (1, 2):
                for i in range(4):
                    w.spawn(owner, ("archer", "knight", "villager", "archer")[i], (8+3.5*owner, 6+2*i))
            for _ in range(36):
                if w.outcome:
                    break
                u = rng.choice(list(w.units.values()))
                if not w.players[u.owner].defeated:
                    ok(w, u.owner, Order(u.id, "idle") if rng.random() < .3 else
                       Order(u.id, "assault", point=(12+rng.random(), 9)))
                w.step()
            whole = {(b["actor"], b["burst"]): b for b in self.check(w)["bursts"]}
            for i in range(1, len(w.events)):       # also within one tick
                log = w.events[i:]
                result = report(log, tick=w.tick)
                with self.subTest(seed=seed, cut=i):
                    self.assertEqual(result["issues"], [])
                    self.assertFalse(log[0]["tick"] and result["complete"])
                    self.assertEqual(flying(result)-physical(w), Counter())
                    self.assertAlmostEqual(result["totals"]["actual"], sum(
                        e["damage"] for e in log if e["event"] == "damage" and "burst" in e))
                    for burst in result["bursts"]:
                        real = whole[burst["actor"], burst["burst"]]
                        self.assertIn(burst["target"], (None, real["target"]))
                        self.assertIn(burst["end"], ("unknown", real["end"]))
                        seen["announced" if burst["announced"] else "older"] += 1
                        seen.update(row["status"] for row in burst["segments"])
        for key in ("announced", "older", "sent", "earlier"):
            self.assertGreater(seen[key], 0, key)


class SeatTests(LifecycleCase):
    """Conquest with three seats. Seat 1 owns a tower only, so it is out in the first tick."""

    def field(self, *, systems=None, hz=10, limit=60, interrupt="cancel", teams=(None, None, None), extra=None):
        slots = [Slot(k, age=3, team=team) for k, team in zip((1, 2, 3), teams)]
        w = World(Grid.plain(40, 24), slots, seed=5, hz=hz, victory="conquest", limit_s=limit,
                  rules=rules(tower=dict(attack=5, windup=0, reload=2, accuracy=1)),
                  systems={"bursts": dict(schema=SCHEMA, weapons={
                      "tower": weapon([(0, 2, 5), (.3, 1, 5), (.75, 1, 5)], interrupt), **(extra or {})}),
                      **(systems or {})})
        self.tower = w.spawn(1, "tower", (10, 8))
        self.victim, self.third = w.spawn(2, "villager", (15, 8)), w.spawn(3, "villager", (30, 20))
        return w

    def test_a_seat_that_is_out_sends_no_further_segment(self):
        """The reviewed case, with and without a time cut in that very tick."""
        for limit in (.1, 60):
            for systems in ({}, {"endgame": {}}, {"endgame": {"eliminated": "keep"}, "projectiles": {}}):
                for interrupt in ("cancel", "commit"):
                    with self.subTest(limit=limit, systems=systems, interrupt=interrupt):
                        w = self.field(systems=systems, limit=limit, interrupt=interrupt)
                        result = self.play(w, 1)
                        self.assertTrue(w.players[1].defeated)
                        self.assertIn(self.tower, w.units)
                        self.assertEqual(w.outcome, dict(status="timeout", winners=[]) if limit == .1 else None)
                        self.assertEqual(ends(w), [("defeated", 1, 0, 2)])
                        self.assertEqual(events(w, "burst_end")[0]["tick"], 1)
                        self.assertEqual(w.systems.bursts.state(), {"active": []})
                        total = result["totals"]
                        self.assertEqual((total["open"], total["pending"], total["in_flight"]), (0, 0, 2))
                        if w.outcome is None:       # the released shots still arrive, and no others
                            self.play(w, 30)
                            self.assertEqual((w.outcome, [d for _, d in hits(w, self.tower)]), (None, [5, 5]))
                            self.assertEqual(len(events(w, "fire")), 1)

    def test_the_same_elimination_at_4_10_and_20_hz(self):
        for hz in (4, 10, 20):
            with self.subTest(hz=hz):
                w = self.field(hz=hz, limit=1/hz)
                total = self.play(w, 1)["totals"]
                self.assertEqual((w.tick, w.outcome["status"], ends(w)), (1, "timeout", [("defeated", 1, 0, 2)]))
                self.assertEqual((total["open"], total["pending"], total["in_flight"]), (0, 0, 2))

    def test_clearing_takes_the_attacker_and_its_shots(self):
        for mode in ("remove", "kill"):
            for limit in (.1, 60):
                with self.subTest(mode=mode, limit=limit):
                    w = self.field(systems={"endgame": {"eliminated": mode}}, limit=limit)
                    total = self.play(w, 1)["totals"]
                    self.assertNotIn(self.tower, w.units)
                    self.assertEqual(ends(w), [("attacker_gone", 1, 0, 2)])
                    self.assertEqual((total["voided"], total["in_flight"], total["open"]), (2, 0, 0))

    def test_a_time_cut_keeps_the_plans_of_seats_still_in_the_match(self):
        """A team mate fires on, whether the seat beside it is kept or cleared."""
        for mode in ("keep", "remove", "kill"):
            with self.subTest(mode=mode):
                w = self.field(systems={"endgame": {"eliminated": mode}}, limit=.2, teams=(1, 2, 1),
                               extra={"knight": weapon(SMALL)})
                other = w.spawn(3, "knight", (14.1, 8))
                attack(w, other, self.victim)
                result = self.play(w, 5)
                self.assertEqual((w.tick, w.outcome["status"]), (2, "timeout"))
                self.assertEqual([w.players[k].defeated for k in (1, 2, 3)], [True, False, False])
                plans = {b["actor"]: b for b in result["bursts"]}
                self.assertEqual(plans[self.tower]["end"], "defeated" if mode == "keep" else "attacker_gone")
                self.assertIsNone(plans[other]["end"])
                self.assertEqual([r["status"] for r in plans[other]["segments"]], ["sent", "pending", "pending"])
                self.assertEqual((result["totals"]["open"], result["totals"]["pending"]), (1, 2))

    def test_results_tell_the_loser_from_the_winner(self):
        """Seat 2 goes out while both sides hold a plan. A result leaves neither, a cut one."""
        for tiebreak, status in (("timeout", "timeout"), ("draw", "draw"), ("score", "win")):
            with self.subTest(tiebreak=tiebreak):
                w = self.field(systems={"endgame": {"time": {"limit_s": .1, "tiebreak": tiebreak},
                                                    "score": {"weights": {"units": 1}}}},
                               extra={"knight": weapon(SMALL)})
                other = w.spawn(3, "knight", (14.1, 8))
                attack(w, other, self.victim)
                result = self.play(w, 1)
                self.assertEqual(w.outcome["status"], status)
                self.assertNotIn(1, w.outcome["winners"])
                plans = {b["actor"]: b["end"] for b in result["bursts"]}
                self.assertEqual(plans, {self.tower: "defeated",
                                         other: None if status == "timeout" else "match_ended"})

    def test_a_real_winner_and_an_eliminated_seat_in_one_tick(self):
        """The last unit of seat 2 dies while its tower and the winner both hold a plan."""
        for wait in (True, False):
            with self.subTest(await_shots=wait):
                w = World(Grid.plain(40, 24), [Slot(1, age=3), Slot(2, age=3)], seed=5, hz=10, victory="conquest",
                          rules=rules(tower=dict(attack=5, windup=0, reload=2, accuracy=1), **WEAK),
                          systems={"bursts": dict(schema=SCHEMA, weapons={
                              "tower": weapon([(0, 1, 1), (.5, 1, 1)]), "knight": weapon(SMALL)}),
                              "endgame": {"await_shots": wait}})
                tower, house = w.spawn(2, "tower", (10, 8)), w.spawn(2, "house", (16, 8))
                last = w.spawn(2, "villager", (20, 16), hp=1)
                a, b = w.spawn(1, "knight", (14.4, 8)), w.spawn(1, "militia", (20.8, 16))
                attack(w, a, house)
                attack(w, b, last)
                while not w.players[2].defeated:
                    self.play(w, 1)
                out = w.tick
                self.assertIn(tower, w.units)
                self.assertNotIn(tower, w.systems.bursts.active)
                result = self.play(w, 40)
                self.assertEqual(w.outcome, dict(status="win", winners=[1]))
                self.assertEqual((result["totals"]["open"], result["totals"]["pending"]), (0, 0))
                self.assertLessEqual(max(e["tick"] for e in events(w, "fire", tower)), out)

    def test_resigning_seats_leave_no_plan_and_the_others_go_on(self):
        for mode in ("remove", "kill"):
            with self.subTest(mode=mode):
                w = self.field(systems={"endgame": {"resign": {"mode": mode}}}, extra={"knight": weapon(SMALL)})
                a, b = w.spawn(3, "knight", (14.1, 8)), w.spawn(2, "knight", (29.1, 20))
                attack(w, a, self.victim)
                attack(w, b, self.third)
                self.play(w, 2)
                self.assertEqual(set(w.systems.bursts.active), {a, b})
                ok(w, 3, Order(a, "resign"))
                result = self.play(w, 1)
                self.assertEqual({b["actor"]: b["end"] for b in result["bursts"]}[a], "attacker_gone")
                result = self.play(w, 20)
                self.assertEqual((w.outcome["winners"], result["totals"]["open"]), ([2], 0))

    def test_the_report_notices_a_plan_that_outlives_its_seat(self):
        w = self.field(limit=.1)
        self.play(w, 1)
        log = [e for e in w.events if e["event"] != "burst_end"]
        self.assertTrue(any("outlived the defeat" in x for x in report(log, tick=1)["issues"]))
        # A window without the births cannot name the seat of a plain shot, so it stays unknown.
        window = report([e for e in log if e["tick"]], tick=1)
        self.assertEqual((window["ok"], window["complete"]), (True, False))
        late = [dict(e, tick=2) if e["event"] == "burst_end" else e for e in w.events]
        self.assertTrue(any("outlived the defeat" in x for x in report(late)["issues"]))

    def test_forks_saves_and_replays_carry_the_ending(self):
        config = dict(schema="sim.scenario.v1", map=dict(width=40, height=24), seed=5, hz=10, limit_s=60,
                      victory="conquest", slots=[dict(id=k, age=3) for k in (1, 2, 3)],
                      units=[dict(label="t", kind="tower", owner=1, pos=[10, 8]),
                             dict(label="b", kind="villager", owner=2, pos=[15, 8]),
                             dict(label="c", kind="villager", owner=3, pos=[30, 20])],
                      systems={"bursts": dict(schema=SCHEMA, weapons={"tower": weapon([(0, 2, 5), (.3, 1, 5)])}),
                               "endgame": {"eliminated": "keep"}})
        for limit in (.1, 60):
            with self.subTest(limit=limit), TemporaryDirectory() as folder:
                game = Session.scenario({**config, "limit_s": limit},
                                        rules=rules(tower=dict(attack=5, windup=0, reload=2, accuracy=1)))
                root = game.fork()
                game.step({k: [] for k in game.required}, ticks=1)
                self.assertEqual([e["reason"] for e in game.referee_events() if e["event"] == "burst_end"],
                                 ["defeated"])
                path = Path(folder) / "out.json"
                game.save(path)
                copies = [game.fork(), Session.load(path, expected=game.checksum), Session.loads(game.dumps())]
                root.step({k: [] for k in root.required}, ticks=1)
                for copy in (*copies, root):
                    self.assertEqual(copy.checksum, game.checksum)
                    self.assertEqual(copy._world.systems.bursts.state(), {"active": []})
                if limit == 60:
                    for branch in (game, *copies, root):
                        for _ in range(15):
                            branch.step({k: [] for k in branch.required}, ticks=1)
                        self.assertEqual((branch.checksum, report(branch.referee_events())),
                                         (game.checksum, report(game.referee_events())))


if __name__ == "__main__":
    unittest.main()
