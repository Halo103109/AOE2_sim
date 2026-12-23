"""Natural ends and open results of scripted team matches, from command to outcome.

Synthetic PER/XS only. Every end below comes from an accepted script command, a
manual seat's command or a real attack. No outcome, flag or unit is written by a
test. World events and script registers are referee evidence for assertions and
never reach a package.
"""
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import Match, openings
from sim.per import Seat, host_restart
from sim.per.host_controller import HostController
from sim.per.host_match import Schedule, ScriptMatch
from sim.session import Session
from sim.tests.test_host_match import local, simple
from sim.tests.test_host_team_flow import (
    ALLY, CADENCE, COUNTER, MOVED, NUMBERS, TEAMS, own, patrol, referee_goals)
from sim.tests.test_host_vm import script

SIDE = {4: "a", 2: "a", 7: "b", 5: "b"}         # script number -> team, whatever the seat


def quitting(plan):
    """One package for every seat. ``plan`` maps a script number to its exit second."""
    rules = ["""
(defrule (true) => (xs-script-call "Remember")
  (up-get-fact players-in-game ally 11) (up-get-fact players-in-game enemy 12)
  (up-find-player ally find-ordered 13) (up-find-player enemy find-ordered 14))"""]
    for n in sorted(NUMBERS):
        rules.append(f"""
(defrule (true) => (set-goal {40+n} 0))
(defrule (player-in-game player-{n}) => (set-goal {40+n} 1))""")
    for n, second in plan.items():
        rules.append(f"\n(defrule (player-number player-{n}) (game-time >= {second}) => (resign))")
    return local("".join(rules), COUNTER)


def duel(packages, *, moved=False, cadence=CADENCE, limit_s=60, endgame=None, **options):
    """A 2v2 with sparse numbers. ``packages`` is shared or keyed by script number."""
    numbers = {n: MOVED[p] for n, p in NUMBERS.items()} if moved else NUMBERS
    if not isinstance(packages, dict):
        packages = dict.fromkeys(numbers, packages)
    book = openings()
    book["systems"] = {"endgame": {"detail": True, **(endgame or {})}}
    game = ScriptMatch(
        Match(teams=(2, 1, 2, 1) if moved else TEAMS, spacing=25, rotation=int(moved), limit_s=limit_s),
        {numbers[n]: package for n, package in packages.items()}, numbers=numbers, seed=5, book=book,
        schedules={numbers[n]: Schedule(every=k) for n, k in cadence.items()}, **options)
    return game, numbers


def named(numbers, seats):
    """Seats as sorted script numbers, comparable after a change of seat ids."""
    names = {p: n for n, p in numbers.items()}
    return tuple(sorted(names[p] for p in seats))


def referee_exits(game, numbers):
    """(tick, script number, cause) of each defeat in the order it was settled."""
    return [(e["tick"], *named(numbers, [e["owner"]]), e.get("reason", "eliminated"))
            for e in game._game.referee_events() if e["event"] == "defeated"]


def reason(game):
    return game._game.referee_report()["reason"]


class ResignationTests(TestCase):
    plan = {2: 3, 7: 6, 5: 10}
    # Scans are due every 4, 3 and 5 ticks at 2 Hz. A resignation settles one tick later.
    exits = [(9, 2, "resigned"), (13, 7, "resigned"), (21, 5, "resigned")]

    def test_ally_plays_on_and_wins_only_after_the_last_enemy_leaves(self):
        histories = []
        for kw in ({}, dict(moved=True), dict(reverse=True)):
            with self.subTest(**kw):
                game, numbers = duel(quitting(self.plan), **kw)
                scans, history = {n: {} for n in numbers}, []
                out = {n: tick for tick, n, _ in self.exits}
                while not game.done:
                    tick, active = game.turn.tick, named(numbers, game._game.active)
                    # A seat leaves the roster on its own exit tick and never earlier.
                    self.assertEqual(active, tuple(sorted(n for n in numbers if tick < out.get(n, 99))))
                    self.assertEqual((game.turn.status, game.turn.winners), ("running", ()))
                    due = min(k*(tick//k+1) for k in (CADENCE[n] for n in active))
                    self.assertEqual(game.interval, due-tick)
                    game.step()
                    row = {}
                    for n, p in numbers.items():
                        frame = game.frame(p)
                        self.assertEqual(frame.active, not game.done and game.turn.tick < out.get(n, 99))
                        if n in active and tick % CADENCE[n] == 0:
                            self.assertEqual(game.scan_summary(p)["tick"], tick)
                            scans[n][tick] = referee_goals(game, p, 11, 12, 13, 14, 42, 44, 45, 47)
                        else:
                            self.assertEqual((frame.orders, frame.receipts), ((), ()))
                        row[n] = [(o.verb, r.accepted) for o, r in zip(frame.orders, frame.receipts, strict=True)]
                    history.append((game.turn.tick, row))
                self.assertEqual(referee_exits(game, numbers), self.exits)
                self.assertEqual((game.turn.tick, game.turn.status, reason(game)), (21, "win", "resign"))
                # The ally that left first shares the team result. No enemy does.
                self.assertEqual(named(numbers, game.turn.winners), (2, 4))
                self.assertEqual({n: list(rows) for n, rows in scans.items()},
                                 {4: list(range(0, 21, 2)), 2: [0, 4, 8], 7: [0, 3, 6, 9, 12],
                                  5: [0, 5, 10, 15, 20]})
                # Exactly one accepted command per leaver, and nothing from anybody else.
                self.assertEqual([(n, r[n]) for _, r in history for n in r if r[n]],
                                 [(n, [("resign", True)]) for n in (2, 7, 5)])
                # Own view of number 4: its ally is gone from tick 10, one enemy from tick 14.
                self.assertEqual(scans[4][8], (1, 2, 2, 5, 1, 1, 1, 1))
                self.assertEqual(scans[4][10], (0, 2, -1, 5, 0, 1, 1, 1))
                self.assertEqual(scans[4][14], (0, 1, -1, 5, 0, 1, 1, 0))
                # Number 5 loses an enemy at first and its own ally afterwards.
                self.assertEqual(scans[5][5], (1, 2, 7, 2, 1, 1, 1, 1))
                self.assertEqual(scans[5][10], (1, 1, 7, 4, 0, 1, 1, 1))
                self.assertEqual(scans[5][15], (0, 1, -1, 4, 0, 1, 1, 0))
                histories.append((history, scans))
        self.assertEqual(histories[1], histories[0])
        self.assertEqual(histories[2], histories[0])

    def test_lopsided_or_untouched_teams_stay_undecided_at_the_limit(self):
        for plan, active in (({}, (2, 4, 5, 7)), ({2: 3}, (4, 5, 7)), ({2: 3, 7: 6}, (4, 5))):
            with self.subTest(plan=plan):
                game, numbers = duel(quitting(plan), limit_s=12)
                game.run(23)
                self.assertEqual((game.turn.status, named(numbers, game._game.active)), ("running", active))
                game.run(99)
                self.assertEqual((game.turn.tick, game.turn.status, game.turn.winners), (24, "timeout", ()))
                self.assertEqual(reason(game), "timeout")
                self.assertEqual([n for _, n, _ in referee_exits(game, numbers)], list(plan))

    def test_same_tick_exits_are_told_apart_by_the_sides_that_remain(self):
        same = dict.fromkeys(NUMBERS, 2)
        cases = (
            # Everybody on one tick: nobody is left to win.
            (dict.fromkeys(NUMBERS, 3), same, 7, "draw", ()),
            # One seat of each team on one tick: both teams are still there.
            ({4: 3, 7: 3}, same, 24, "timeout", ()),
            # Three on one tick leave one seat, whose resigned ally also wins.
            ({4: 3, 7: 3, 5: 3}, same, 7, "win", (2, 4)),
            # The same intention, but team b scans first. Team a's turn never comes.
            (dict.fromkeys(NUMBERS, 3), {4: 4, 2: 4, 7: 3, 5: 3}, 7, "win", (2, 4)),
            (dict.fromkeys(NUMBERS, 3), {4: 3, 2: 3, 7: 4, 5: 4}, 7, "win", (5, 7)),
        )
        for plan, cadence, tick, status, winners in cases:
            with self.subTest(plan=plan, cadence=cadence):
                game, numbers = duel(quitting(plan), cadence=cadence, limit_s=12)
                game.run(99)
                self.assertEqual((game.turn.tick, game.turn.status), (tick, status))
                self.assertEqual(named(numbers, game.turn.winners), winners)
                issued = {n for n, p in numbers.items()
                          if game.report()["scripts"][str(p)]["accepted"].get("resign")}
                self.assertEqual(issued, {n for _, n, _ in referee_exits(game, numbers)})
                self.assertEqual(issued, set(plan) if cadence is same
                                 else set(plan) - set(winners))

    def test_survivor_credit_is_an_explicit_choice(self):
        game, numbers = duel(quitting(self.plan), endgame={"credit": "survivors"})
        game.run(99)
        self.assertEqual((game.turn.tick, game.turn.status), (21, "win"))
        self.assertEqual(named(numbers, game.turn.winners), (4,))

    def test_an_exit_must_settle_by_the_limit_tick(self):
        """At limit tick 8 a command from tick 7 still decides. One due at tick 8 is too late."""
        for every, status, winners in ((7, "win", (2, 4)), (8, "timeout", ())):
            with self.subTest(every=every):
                game, numbers = duel(quitting({7: 3, 5: 3}), cadence=dict.fromkeys(NUMBERS, every), limit_s=4)
                game.run(99)
                self.assertEqual((game.turn.tick, game.turn.status), (8, status))
                self.assertEqual(named(numbers, game.turn.winners), winners)
                self.assertEqual(len(referee_exits(game, numbers)), 2 if winners else 0)


class FinishedMatchTests(TestCase):
    def closed(self, game):
        """No way forward, and no refused attempt leaves a trace."""
        report, log = game.report(), game._game.dumps()
        self.assertTrue(game.done)
        self.assertEqual((game.required, game._game.active), ((), ()))
        for call in (game.step, lambda: game.step({}), lambda: game.step(ticks=1)):
            with self.assertRaisesRegex(ValueError, "session finished"):
                call()
        for seat in game._game.seats:
            self.assertFalse(game.frame(seat).active)
            if seat in game._scripts:
                with self.assertRaisesRegex(ValueError, "active script"):
                    game.scan_probe(seat)
        self.assertEqual(game.run(game.turn.tick+20), game.turn)
        self.assertEqual((game.report(), game._game.dumps()), (report, log))

    def test_every_kind_of_end_is_final_and_survives_fork_and_restart(self):
        everyone = dict.fromkeys(NUMBERS, 3)
        for plan, status in (({2: 3, 7: 6, 5: 6}, "win"), (everyone, "draw"), ({2: 3}, "timeout")):
            with self.subTest(status=status):
                cadence = dict.fromkeys(NUMBERS, 2) if status == "draw" else CADENCE
                root, _ = duel(quitting(plan), cadence=cadence, limit_s=9)
                game = root.fork()
                game.run(6)
                branch = game.fork()
                game.run(99)
                self.assertEqual(game.turn.status, status)
                self.closed(game)
                self.closed(game.fork())
                # The fork taken before the end reaches the same end by itself.
                self.assertEqual(branch.turn.status, "running")
                branch.run(99)
                self.assertEqual(branch.report(), game.report())
                restored = host_restart.loads(root, host_restart.dumps(game))
                self.assertEqual(restored.report(), game.report())
                self.closed(restored)
                replay = Session.loads(game._game.dumps())
                self.assertEqual(replay.turn, game.turn)
                with self.assertRaisesRegex(ValueError, "session finished"):
                    replay.step({})

    def test_two_people_leave_one_by_one_before_the_script_wins(self):
        book = openings()
        book["systems"] = {"endgame": {}}
        game = ScriptMatch(Match(teams=(3, 3, None), spacing=25), {3: simple()}, humans=(1, 2),
                           numbers={6: 1, 3: 2, 8: 3}, book=book, schedule=Schedule(every=3))
        bye = {k: [Order(own(game, k, "town_center")[0].id, "resign")] for k in (1, 2)}
        game.step({1: bye[1], 2: []})
        self.assertEqual((game.turn.tick, game.turn.status, game.required), (3, "running", (2,)))
        self.assertEqual(game.observe(1).own, ())
        before = game.report()
        # The seat that left can no longer send anything, not even an empty batch.
        with self.assertRaisesRegex(ValueError, "existing seats"):
            game.step({1: [], 2: []})
        self.assertEqual(game.report(), before)
        game.step({2: []})
        self.assertEqual((game.turn.tick, game.scan_summary(3)["tick"]), (6, 3))
        game.step({2: bye[2]})
        self.assertEqual((game.turn.tick, game.turn.status, game.turn.winners), (7, "win", (3,)))
        self.closed(game)


# Public match settings: a seat lives as long as its scout does.
KEY_SCOUT = {"alive": {"units": ["scout"], "producers": False}}


class CombatEndTests(TestCase):
    def fight(self, packages, **options):
        """Play to the end and check the chain behind each elimination."""
        game, numbers = duel(packages, endgame=KEY_SCOUT, **options)
        attackers = set()
        while not game.done:
            before = {n: game.observe(p) for n, p in numbers.items()}
            game.step()
            for n, p in numbers.items():
                for order, receipt in zip(game.frame(p).orders, game.frame(p).receipts, strict=True):
                    self.assertIn(order.verb, ("move", "attack", "train"))
                    if order.verb == "attack" and receipt.accepted:
                        prey = next(c.owner for c in before[n].visible if c.id == order.target)
                        attackers.add((n, *named(numbers, [prey])))
        deaths = [e for e in game._game.referee_events() if e["event"] == "death"]
        self.assertEqual([(e["tick"], *named(numbers, [e["owner"]]), "eliminated") for e in deaths],
                         referee_exits(game, numbers))
        for e in deaths:
            victim, = named(numbers, [e["owner"]])
            killer, = named(numbers, [e["source"] >> 32])
            self.assertEqual((e["kind_name"], e["reason"]), ("scout", "combat"))
            # The killer's own script had ordered that attack on a visible enemy.
            self.assertIn((killer, victim), attackers)
            self.assertNotEqual(SIDE[killer], SIDE[victim])
        return game, numbers

    def test_a_fallen_ally_shares_a_win_earned_by_real_attacks(self):
        outcomes = []
        for kw in ({}, dict(moved=True), dict(reverse=True)):
            with self.subTest(**kw):
                game, numbers = self.fight(patrol(), **kw)
                exits = referee_exits(game, numbers)
                self.assertEqual((game.turn.status, reason(game)), ("win", "conquest"))
                self.assertEqual(game.turn.tick, exits[-1][0])
                standing = set(NUMBERS) - {n for _, n, _ in exits}
                self.assertEqual(len(standing), 1)
                hero, = standing
                self.assertEqual(named(numbers, game.turn.winners), tuple(sorted((hero, ALLY[hero]))))
                self.assertEqual(len(own(game, numbers[hero], "scout")), 1)
                # The hero kept scanning after its ally fell, up to the last blow.
                fell = next(tick for tick, n, _ in exits if n == ALLY[hero])
                last = {n: game.scan_summary(p)["tick"] for n, p in numbers.items()}
                self.assertLess(last[ALLY[hero]], fell)
                self.assertGreater(last[hero], fell+CADENCE[hero])
                self.assertLess(last[hero], game.turn.tick)
                self.assertEqual(referee_goals(game, numbers[hero], 11, 12, 13), (0, 1, -1))
                # An eliminated seat keeps its buildings but owns no result by itself.
                self.assertTrue(own(game, numbers[ALLY[hero]], "town_center"))
                outcomes.append((game.turn.tick, exits, named(numbers, game.turn.winners)))
        self.assertEqual(outcomes, [outcomes[0]]*3)

        # Same ground and numbers, but that team no longer strikes back.
        winners = outcomes[0][-1]
        packages = {n: patrol("neutral" if n in winners else "enemy") for n in NUMBERS}
        game, numbers = self.fight(packages)
        self.assertEqual(game.turn.status, "win")
        self.assertEqual(set(named(numbers, game.turn.winners)), set(NUMBERS) - set(winners))
        self.assertEqual({n for _, n, _ in referee_exits(game, numbers)}, set(winners))

        # Cut the first fight at the final blow and one tick before it.
        end = outcomes[0][0]
        for limit, expected in ((end, ("win", winners)), (end-1, ("timeout", ()))):
            with self.subTest(limit=limit):
                game, numbers = self.fight(patrol(), limit_s=limit/2)
                self.assertEqual(game.turn.tick, limit)
                self.assertEqual((game.turn.status, named(numbers, game.turn.winners)), expected)
                self.assertEqual(len(referee_exits(game, numbers)), 3 if expected[1] else 2)

    def siege(self, code):
        """Default conquest without optional systems. Archers shoot one kind of building."""
        grid = Grid.plain(44, 30)
        starts = {9: (8, 15), 4: (8, 24), 6: (34, 15)}
        w = World(grid, [Slot(9, 3), Slot(4, 3), Slot(6)], hz=2, victory="conquest", limit_s=60)
        self.addCleanup(audit, w)
        for i in range(3):
            w.spawn(9, "archer", (24.5, 14.5+i))
        w.spawn(4, "villager", (8.5, 24.5))
        w.spawn(6, "barracks", (30.5, 15.5), hp=30)
        w.spawn(6, "house", (30, 20), hp=30)
        ai = HostController(script(f"""
(defrule (true) => (set-strategic-number sn-focus-player-number 7) (up-full-reset-search)
  (up-find-local c: 4 c: 9) (up-find-remote c: {code} c: 1) (up-get-search-state 70))
(defrule (up-compare-goal 72 c:> 0) => (up-target-objects 0 action-default -1 -1))"""),
                            Seat(9, grid.rows, starts, teams={9: 3, 4: 3, 6: None}, numbers={2: 9, 5: 4, 7: 6}),
                            rules=w.rules)
        airborne = 0
        while w.outcome is None:
            receipts = w.issue({9: ai(w.observe(9))})
            self.assertFalse([why for _, _, why in receipts if why])
            w.step()
            airborne = max(airborne, len(w.shots))
        self.assertGreater(airborne, 0)
        with self.assertRaisesRegex(ValueError, "finished"):
            w.step()
        with self.assertRaisesRegex(ValueError, "closed"):
            w.issue({9: []})
        deaths = [(e["owner"], e["kind_name"], e["source"] >> 32) for e in w.events if e["event"] == "death"]
        return w, deaths, [u.kind for u in w.units.values() if u.owner == 6]

    def test_default_conquest_needs_the_last_production_building_not_any_building(self):
        w, deaths, left = self.siege(12)
        self.assertEqual((deaths, left), ([(6, "barracks", 9)], ["house"]))
        # Seat 4 never acted. It wins as the attacker's team mate.
        self.assertEqual(w.outcome, {"status": "win", "winners": [4, 9]})
        self.assertLess(w.tick, w.limit)
        w, deaths, left = self.siege(70)
        self.assertEqual((deaths, left), ([(6, "house", 9)], ["barracks"]))
        self.assertEqual((w.outcome, w.tick), ({"status": "timeout", "winners": []}, w.limit))
