"""One passage through a barrier, from public sight to damage on one real World.

Every seat 1 order comes from the synthetic scripts below. The river is public
terrain. Only its single ford differs between branches: left open, closed by a
seat 2 wall that has to be seen, or flooded on the public map. Seat 2 issues
nothing except the removal of its own wall. Scans are strict unless stated.
"""
from copy import deepcopy
from dataclasses import replace
from math import dist
from unittest import TestCase
from unittest.mock import patch

from sim import Grid, Order, Slot, World
from sim.combat import damage
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.host_path import KnownRoutes
from sim.per.language import ScriptError
from sim.rules import Rules
from sim.tests.test_host_vm import script


RIVER, FORD = 20, 26
WALL = (RIVER+.5, FORD+.5)
NEAR, FAR = (23.5, 11.5), (27.5, 11.5)      # inside and outside the house's sight
STARTS = {1: (5, 6), 2: (35, 6)}

GROUP = """
(defrule (true) =>
  (set-strategic-number sn-focus-player-number 2)
  (up-full-reset-search) (up-find-local c: militia c: 10)
  (up-create-group 0 0 c: 3) (disable-self))
"""
# Goal 43: remote list size. The group, not a fresh search, supplies the actors.
ATTACK = """
(defrule (true) =>
  (up-full-reset-search)
  (up-find-remote c: spearman c: 5)
  (up-get-search-state 41)
  (up-set-group 1 c: 3))
(defrule (up-compare-goal 43 c:> 0) => (up-target-objects 0 action-default -1 -1))
"""
# A blind advance to a public point across the river, before any contact.
ADVANCE = """
(defrule (true) =>
  (set-goal 60 23) (set-goal 61 11)
  (up-full-reset-search) (up-set-group 1 c: 3)
  (up-target-point 60 action-move -1 -1) (disable-self))
"""
# The watcher leaves the ford after two seconds and returns after thirty.
WATCH = """
(defrule (true) => (set-goal 62 5) (set-goal 63 14) (set-goal 64 14) (set-goal 65 26))
(defrule (game-time >= 2) =>
  (up-full-reset-search) (up-find-local c: scout-cavalry c: 1)
  (up-target-point 62 action-move -1 -1) (disable-self))
(defrule (game-time >= 30) =>
  (up-full-reset-search) (up-find-local c: scout-cavalry c: 1)
  (up-target-point 64 action-move -1 -1) (disable-self))
"""
PATH = """
(defrule (true) =>
  (set-goal 60 23) (set-goal 61 11)
  (up-full-reset-search) (up-find-local c: militia c: 1) (up-set-target-object 1 c: 0)
  (up-get-path-distance 60 1 70) (disable-self))
"""


class Game:
    """Real world, one scripted seat, and a complete order, receipt and position log."""

    def __init__(self, src, *, ford="open", foe=NEAR, watcher=False, archer=False, loose=False):
        rows = ["."*RIVER + ("." if y == FORD and ford != "flooded" else "~") + "."*19
                for y in range(30)]
        self.w = w = World(Grid(rows), [Slot(i, age=2) for i in STARTS], hz=2, limit_s=300)
        for owner, pos in STARTS.items():
            w.spawn(owner, "town_center", pos)
        w.spawn(1, "house", (18, 8))
        self.squad = [w.spawn(1, "militia", (15.5, 9.5+i)) for i in range(3)]
        self.archer = w.spawn(1, "archer", (19.5, 11.5)) if archer else None
        self.watcher = w.spawn(1, "scout", (14.5, 26.5)) if watcher else None
        self.foe = w.spawn(2, "spearman", foe) if foe else None
        self.wall = w.spawn(2, "wall", WALL) if ford == "wall" else None
        self.ai = HostController(script(src), Seat(1, rows, STARTS), rules=w.rules,
                                 allow_approximate=loose)
        self.log, self.track, self.views = [], [self.at()], []

    def at(self):
        return tuple(self.w.units[i].pos for i in self.squad)

    def step(self, enemy=()):
        w = self.w
        view = w.observe(1)
        orders = self.ai(view)
        receipts = [r for r in w.issue({1: orders, 2: enemy}) if r[0] == 1]
        self.ai.acknowledge(w.tick, receipts)
        self.views.append(view)
        self.log.append((orders, tuple(r[2] for r in receipts)))
        w.step()
        self.track.append(self.at())

    def to(self, tick):
        while self.w.tick < tick:
            self.step()

    def until(self, test, limit=200):
        while not test():
            if self.w.tick >= limit:
                raise AssertionError(f"condition not reached by tick {limit}")
            self.step()

    def events(self, kind, actors=None):
        actors = self.squad if actors is None else actors
        return [e for e in self.w.events if e["event"] == kind and e["actor"] in actors]

    def orders(self):
        """Every issued order as (tick, order, engine reason)."""
        return [(t, o, r) for t, (orders, receipts) in enumerate(self.log)
                for o, r in zip(orders, receipts, strict=True)]

    def sees(self, kind):
        return any(c.kind == kind for c in self.w.observe(1).visible)

    def first_sight(self, kind):
        return next(v.tick for v in self.views if any(c.kind == kind for c in v.visible))

    @property
    def hp(self):
        return self.w.units[self.foe].hp


class RouteFlowTests(TestCase):
    def attacks(self, g, actors=None):
        """One accepted attack per actor, on the scan that first saw the target."""
        rows = [row for row in g.orders() if row[1].verb == "attack"]
        tick = g.first_sight("spearman")
        view = next(v for v in g.views if v.tick == tick)
        target, = [c.id for c in view.visible if c.kind == "spearman"]
        self.assertEqual(rows, [(tick, Order(i, "attack", target), "") for i in actors or g.squad])
        return tick

    def crossed(self, g):
        """Each soldier passes the river line exactly at the ford, on open ground."""
        for path in zip(*g.track):
            for a, b in zip(path, path[1:]):
                self.assertTrue(g.w.grid.straight(a, b, "land"), (a, b))
            wet = {int(y) for x, y in path if RIVER <= x < RIVER+1}
            self.assertEqual(wet, {FORD})
            self.assertGreater(path[-1][0], RIVER+1)

    def stopped(self, g, since):
        """Blocked once each, then motionless on the near bank without a shot."""
        self.assertEqual([e["tick"] for e in g.events("blocked")], [since+1]*3)
        self.assertEqual(set(g.track[since:]), {g.track[since]})
        self.assertTrue(all(x < RIVER for row in g.track for x, _ in row))
        self.assertFalse(g.events("fire"))

    def strict(self, *games):
        for g in games:
            self.assertEqual(g.ai.state.approximations, set())
            self.assertFalse([r for *_, r in g.orders() if r])

    def test_open_ford_is_the_only_way_to_reach_and_kill_a_target_in_plain_sight(self):
        g = Game(GROUP+ATTACK)
        soldier, enemy = (g.w.rules.types[k] for k in ("militia", "spearman"))
        g.until(lambda: g.events("fire"))
        # Contact existed from the first scan. Only the walk separates it from damage.
        self.assertEqual(self.attacks(g), 0)
        first = g.events("fire")[0]["tick"]
        self.assertGreater(first, 3*g.w.hz*dist(g.track[0][0], NEAR)/soldier.speed)
        g.until(lambda: g.foe not in g.w.units)
        self.crossed(g)
        for path in zip(*g.track):
            walked = sum(map(dist, path, path[1:]))
            self.assertGreater(walked, 3*dist(path[0], NEAR))
        death, = [e for e in g.w.events if e["event"] == "death"]
        self.assertEqual(death["actor"], g.foe)
        self.assertIn(death["source"], g.squad)
        landed = [e for e in g.events("fire") if e["impact"] <= death["tick"]]
        self.assertGreaterEqual(len(landed)*damage(soldier, enemy), enemy.hp)
        # The dead target is not replaced and the finished squad gets no new order.
        g.to(g.w.tick+4)
        self.assertEqual(len(g.orders()), 3)
        self.assertEqual(g.ai.goals[43], 0)
        self.strict(g)

    def test_seen_wall_stops_the_same_accepted_orders_before_the_first_step(self):
        opened, closed = (Game(GROUP+ATTACK, ford=f, watcher=True) for f in ("open", "wall"))
        opened.until(lambda: opened.events("fire"))
        closed.to(opened.w.tick+10)
        self.assertEqual(opened.w.grid.rows, closed.w.grid.rows)
        self.assertEqual((self.attacks(opened), self.attacks(closed)), (0, 0))
        self.assertEqual(closed.first_sight("wall"), 0)
        self.crossed(opened)
        self.assertLess(opened.hp, closed.hp)
        # Acceptance is not arrival: the target stays visible, whole and out of reach.
        self.stopped(closed, 0)
        self.assertEqual(closed.hp, closed.w.rules.types["spearman"].hp)
        self.assertTrue(closed.sees("spearman"))
        self.assertEqual({closed.w.units[i].order.verb for i in closed.squad}, {"attack"})
        self.strict(opened, closed)

    def test_blocked_passage_stops_feet_but_not_arrows(self):
        src = GROUP.replace("(up-create-group", "(up-find-local c: archer c: 1) (up-create-group")
        g = Game(src+ATTACK, ford="wall", watcher=True, archer=True)
        g.to(6)
        self.attacks(g, (*g.squad, g.archer))
        self.stopped(g, 0)
        # The archer stands on the near bank and hits across it.
        landed = [e for e in g.events("fire", (g.archer,)) if e["impact"] <= g.w.tick]
        self.assertTrue(landed)
        self.assertEqual(g.w.units[g.archer].pos, (19.5, 11.5))
        self.assertEqual(g.w.rules.types["spearman"].hp-g.hp, len(landed)*damage(
            g.w.rules.types["archer"], g.w.rules.types["spearman"]))
        self.strict(g)

    def test_unscouted_wall_changes_nothing_until_a_soldier_sees_it(self):
        opened, closed = (Game(GROUP+ATTACK, ford=f) for f in ("open", "wall"))
        while not closed.sees("wall"):
            self.assertEqual(opened.w.observe(1), closed.w.observe(1))
            for g in (opened, closed):
                g.step()
            self.assertEqual(opened.log, closed.log)
            self.assertEqual(opened.track, closed.track)
        seen = closed.w.tick
        sight = closed.w.rules.types["militia"].sight
        self.assertLessEqual(min(dist(p, WALL) for p in closed.at()), sight)
        self.assertGreater(min(dist(p, WALL) for p in closed.track[-2]), sight)
        self.assertGreater(dist(closed.track[0][0], closed.at()[0]), 5)
        for g in (opened, closed):
            g.to(seen+80)
        self.assertEqual(closed.first_sight("wall"), seen)
        self.stopped(closed, seen)
        self.assertEqual(closed.hp, closed.w.rules.types["spearman"].hp)
        self.crossed(opened)
        self.assertLess(opened.hp, closed.hp)
        self.strict(opened, closed)

    def test_unseen_reopening_stays_unknown_until_the_watcher_returns(self):
        shut = Game(GROUP+ATTACK+WATCH, ford="wall", watcher=True)
        shut.to(30)
        self.assertFalse(shut.sees("wall"))
        self.assertEqual([c.kind for c in shut.w.observe(1).memory], ["wall"])
        gone = deepcopy(shut)
        gone.step([Order(gone.wall, "retire")])
        self.assertNotIn(gone.wall, gone.w.units)
        shut.step()
        while gone.w.observe(1).memory and gone.w.tick < 120:
            self.assertEqual(shut.w.observe(1), gone.w.observe(1))
            shut.step()
            gone.step()
        back = gone.w.tick
        self.assertGreater(back, 30*gone.w.hz)
        self.assertTrue(shut.sees("wall"))
        self.assertFalse(gone.sees("wall"))
        self.assertEqual(shut.log, gone.log)
        # Remembered, not actual, obstacles held the squad for all that time.
        self.stopped(gone, 0)
        gone.until(lambda: gone.events("fire"))
        shut.to(gone.w.tick)
        # The original orders resume. No soldier is commanded twice.
        self.assertEqual(self.attacks(gone), 0)
        self.assertEqual({e["tick"] for e in gone.events("start")}, {back+1})
        self.crossed(gone)
        self.stopped(shut, 0)
        self.assertLess(gone.hp, shut.hp)
        self.strict(shut, gone)

    def test_unscouted_enemy_leaves_no_trace_in_orders_goals_or_sight(self):
        for ford in ("open", "wall", "flooded"):
            with self.subTest(ford=ford):
                hidden, empty = (Game(GROUP+ATTACK, ford=ford, foe=p) for p in (FAR, None))
                for g in (hidden, empty):
                    g.to(50)
                self.assertIn(hidden.foe, hidden.w.units)
                self.assertEqual(hidden.views, empty.views)
                self.assertEqual(hidden.log, empty.log)
                self.assertEqual(hidden.ai.goals, empty.ai.goals)
                self.assertEqual((hidden.ai.goals[43], hidden.orders()), (0, []))
                self.assertEqual(set(hidden.track), {hidden.track[0]})
                self.strict(hidden, empty)
        # The same enemy and script do act once the enemy stands in public sight.
        shown = Game(GROUP+ATTACK)
        shown.step()
        self.assertEqual(self.attacks(shown), 0)

    def test_blind_advance_fights_only_after_crossing_and_first_contact(self):
        games = {(ford, foe): Game(GROUP+ADVANCE+ATTACK, ford=ford, foe=foe)
                 for ford in ("open", "wall") for foe in (FAR, None)}
        hidden, empty = games["open", FAR], games["open", None]
        while not hidden.sees("spearman"):
            self.assertEqual(hidden.w.observe(1), empty.w.observe(1))
            self.assertLess(hidden.w.tick, 100)
            for g in (hidden, empty):
                g.step()
            self.assertEqual(hidden.log, empty.log)
        contact = hidden.w.tick
        self.assertEqual(hidden.orders(), [(0, Order(i, "move", point=(23, 11)), "")
                                           for i in hidden.squad])
        self.assertTrue(any(x > RIVER+1 for x, _ in hidden.at()))
        hidden.until(lambda: hidden.events("fire"))
        self.assertEqual(self.attacks(hidden), contact)
        self.crossed(hidden)
        hidden.to(hidden.w.tick+2)
        self.assertLess(hidden.hp, hidden.w.rules.types["spearman"].hp)

        # With the ford walled the identical advance never learns of the enemy.
        blocked, control = games["wall", FAR], games["wall", None]
        for g in (blocked, control):
            g.to(hidden.w.tick)
        self.assertEqual(blocked.views, control.views)
        self.assertEqual(blocked.log, control.log)
        self.assertEqual(blocked.orders(), hidden.orders()[:3])
        self.stopped(blocked, blocked.first_sight("wall"))
        self.assertEqual(blocked.hp, blocked.w.rules.types["spearman"].hp)
        self.strict(*games.values())

    def test_flooded_ford_is_public_and_agrees_with_the_path_query(self):
        with self.assertRaisesRegex(ScriptError, "point:public-path"):
            Game(PATH).step()
        opened, flooded = (Game(PATH+GROUP+ADVANCE, ford=f, foe=None, loose=True)
                           for f in ("open", "flooded"))
        # The opening query reads the public map before anyone has moved.
        for g in (opened, flooded):
            g.to(110)
            self.assertEqual(g.ai.state.approximations, {"point:public-path"})
            self.assertEqual([(t, o.verb, r) for t, o, r in g.orders()], [(0, "move", "")]*3)
        self.stopped(flooded, 0)
        self.assertEqual(flooded.ai.goals[70], 65535)
        self.crossed(opened)
        path = [row[0] for row in opened.track]
        self.assertLess(dist(path[-1], (23, 11)), 1)
        self.assertGreater(opened.ai.goals[70], 3*dist(path[0], (23, 11)))
        self.assertAlmostEqual(opened.ai.goals[70], sum(map(dist, path, path[1:])), delta=2)


NONE = 65535


def query(find, goal, *, build=""):
    """The four path answers for the first object found: action 0 and 1, fact 0 and 1."""
    x, y = goal
    facts = "".join(f"(defrule (up-path-distance 60 {i} c:== {NONE}) => (set-goal {72+i} 1))"
                    for i in (0, 1))
    return f"""
        (defrule (true) =>
          (set-goal 60 {x}) (set-goal 61 {y}) (set-goal 72 0) (set-goal 73 0)
          (up-full-reset-search) {find} (up-set-target-object 1 c: 0)
          (up-get-path-distance 60 0 70) (up-get-path-distance 60 1 71))
        {facts} {build}"""


MILITIA = "(up-find-local c: militia c: 1)"


class PathQueryTests(TestCase):
    """The query must agree with this seat's movement layer and know nothing more."""

    def world(self, *, ford=(FORD,), systems=None, slots=None):
        rows = ["."*RIVER + ("." if y in ford else "~") + "."*19 for y in range(30)]
        types = {name: dict(footprint=a, footprint_height=b, hp=250, sight=5, cost=[0, 25, 0, 0], seconds=6)
                 for name, a, b in (("gate", 1, 4), ("beam", 4, 1))}
        rules = Rules.from_dict({"schema": "sim.rules.v1", "label": "path-practice",
                                 "extends": "reference", "types": types})
        w = World(Grid(rows), slots or [Slot(i, age=2, stock=(500,)*4) for i in STARTS],
                  rules=rules, hz=2, limit_s=300, systems=systems)
        for owner, pos in STARTS.items():
            w.spawn(owner, "town_center", pos)
        self.soldier = w.spawn(1, "militia", (15.5, 11.5))
        return w

    def ai(self, w, src, loose=True):
        return HostController(script(src), Seat(1, w.grid.rows, STARTS), rules=w.rules,
                              allow_approximate=loose)

    def ask(self, w, goal=(23, 11), find=MILITIA, view=None):
        ai = self.ai(w, query(find, goal))
        self.assertEqual(ai(view or w.observe(1)), ())
        near, exact, *closed = (ai.goals[i] for i in range(70, 74))
        self.assertEqual(closed, [near == NONE, exact == NONE])
        self.assertEqual(ai.state.approximations, {"point:public-path"})
        self.assertFalse(ai.seat.grid.solid)
        return near, exact

    def assertMovementLayer(self, w):
        view = w.observe(1)
        mine, real = KnownRoutes(view, w.rules, Grid(w.grid.rows)).grid, w.routes[1]
        for medium in ("land", "water"):
            self.assertEqual(mine.navigation_mask(medium), real.navigation_mask(medium))
        self.assertEqual(mine.solid.keys(), real.solid.keys())

    def test_known_walls_of_either_side_close_the_ford_like_water(self):
        w = self.world()
        w.spawn(1, "scout", (14.5, 26.5))
        opened = self.ask(w)
        self.assertTrue(30 < opened[0] < opened[1] < 40)
        self.assertEqual(self.ask(self.world(ford=())), (NONE, NONE))
        for owner in (1, 2):
            with self.subTest(owner=owner):
                walled = w.fork()
                walled.spawn(owner, "wall", WALL)
                self.assertEqual(self.ask(walled), (NONE, NONE))
                self.assertMovementLayer(walled)
                # The near bank stays reachable. An exact visit to the wall does not.
                self.assertLess(self.ask(walled, (19, FORD))[1], 20)
                near, exact = self.ask(walled, (RIVER, FORD))
                self.assertTrue(near < 20 and exact == NONE)

    def test_strict_mode_still_names_the_service_for_fact_and_action(self):
        w = self.world()
        for body in ("(true) => (up-get-path-distance 60 1 70)",
                     "(up-path-distance 60 1 c:< 9) => (set-goal 70 1)"):
            ai = self.ai(w, f"""(defrule (true) => (set-goal 60 23) (set-goal 61 11)
                (up-full-reset-search) {MILITIA} (up-set-target-object 1 c: 0))
                (defrule {body})""", loose=False)
            with self.assertRaisesRegex(ScriptError, "point:public-path"):
                ai(w.observe(1))

    def test_unseen_wall_and_mobile_units_do_not_change_the_answer(self):
        w = self.world()
        opened = self.ask(w)
        hidden = w.fork()
        hidden.spawn(2, "wall", WALL)
        self.assertEqual(hidden.observe(1), w.observe(1))
        self.assertEqual(self.ask(hidden), opened)
        # Soldiers of both sides standing in the ford are not a wall.
        for owner, x in ((1, 20.3), (2, 20.7)):
            w.spawn(owner, "militia", (x, FORD+.5))
        self.assertTrue(any(c.kind == "militia" for c in w.observe(1).visible))
        self.assertEqual(self.ask(w), opened)

    def test_demolition_out_of_sight_stays_remembered_until_scouted(self):
        g = Game(PATH.replace(" (disable-self)", "")+WATCH, ford="wall", watcher=True, foe=None, loose=True)
        g.to(30)
        self.assertFalse(g.sees("wall"))
        g.step([Order(g.wall, "retire")])
        self.assertNotIn(g.wall, g.w.units)
        answers = {}
        while g.w.tick < 90 and False not in answers:
            g.step()
            view = g.views[-1]
            known = any(c.kind == "wall" for c in (*view.visible, *view.memory))
            answers.setdefault(known, set()).add(g.ai.goals[70])
        self.assertGreater(g.w.tick, 60)
        self.assertEqual(answers[True], {NONE})
        self.assertTrue(all(30 < v < 40 for v in answers[False]))

    def test_option_zero_reaches_the_edge_of_a_building_unless_it_is_enclosed(self):
        w = self.world()
        w.spawn(1, "scout", (30.5, 6.5))
        near, exact = self.ask(w, STARTS[2])
        self.assertTrue(near < 60 and exact == NONE)
        for x in range(32, 38):
            for y in range(3, 9):
                if x in (32, 37) or y in (3, 8):
                    w.spawn(2, "wall", (x+.5, y+.5))
        self.assertEqual(self.ask(w, STARTS[2]), (NONE, NONE))
        self.assertMovementLayer(w)

    def test_a_building_or_its_passenger_can_be_the_origin(self):
        w = self.world()
        home = "(up-find-local c: town-center c: 1)"
        passenger = "(fe-filter-garrisoned c: 2) "+MILITIA

        def inside():
            view = w.observe(1)
            center = next(u for u in view.own if u.kind == "town_center")
            return replace(view, own=tuple(replace(u, pos=center.pos, inside=center.id)
                                           if u.id == self.soldier else u for u in view.own))

        out = self.ask(w, (12, 6), home)
        self.assertTrue(4 < out[0] < out[1] < 9)
        self.assertEqual(self.ask(w, (12, 6), passenger, inside()), out)
        for x in range(2, 8):
            for y in range(3, 9):
                if x in (2, 7) or y in (3, 8):
                    w.spawn(1, "wall", (x+.5, y+.5))
        self.assertEqual(self.ask(w, (12, 6), home), (NONE, NONE))
        self.assertEqual(self.ask(w, (12, 6), passenger, inside()), (NONE, NONE))

    def test_gates_follow_the_public_part_of_the_movement_rules(self):
        span, relations = range(24, 28), {"relations": {}}
        for name, owner, systems, foundation, locked, free in (
                ("own", 1, relations, False, False, True),
                ("locked", 1, relations, False, True, False),
                ("unfinished", 1, relations, True, False, False),
                ("no gate rules", 1, None, False, False, False),
                ("enemy", 2, relations, False, False, False)):
            with self.subTest(name):
                w = self.world(ford=span, systems=systems)
                w.spawn(1, "scout", (14.5, 26.5))
                gate = w.spawn(owner, "gate", (20.5, 26), foundation=foundation)
                if locked:
                    # There is no script command for a lock. Set it up as the referee.
                    self.assertEqual(w.issue({1: [Order(gate, "gate_lock")]})[0][2], "")
                w.step()
                self.assertMovementLayer(w)
                near, exact = self.ask(w)
                self.assertEqual((near < NONE, exact < NONE), (free, free))

    def test_staggered_rectangles_fields_and_foundations_match_the_movement_layer(self):
        w = self.world(systems={"relations": {}, "construction": {}})
        for owner, kind, pos, foundation in (
                (1, "beam", (12, 14.5), False), (1, "beam", (15, 15.5), False),
                (1, "gate", (17.5, 18), False), (1, "farm", (10, 20), False),
                (1, "house", (13, 20), True), (2, "beam", (16, 21.5), False),
                (2, "gate", (13.5, 25), False), (2, "farm", (17, 25), False)):
            w.spawn(owner, kind, pos, foundation=foundation)
        w.spawn(1, "scout", (15.5, 23.5))
        w.step()
        kinds = [c.kind for c in w.observe(1).visible]
        self.assertIn("beam", kinds)
        self.assertIn("farm", kinds)
        self.assertMovementLayer(w)
        grid = KnownRoutes(w.observe(1), w.rules, Grid(w.grid.rows)).grid
        # The two offset beams share a two-tile overlap, not a bounding box.
        self.assertEqual([x for x in range(8, 20) if not grid.open(x, 14, "land")], [10, 11, 12, 13])
        self.assertEqual([x for x in range(8, 20) if not grid.open(x, 15, "land")], [13, 14, 15, 16])
        self.assertTrue(grid.open(10, 20, "land"))
        # A diagonal step between touching corners is refused in both layers.
        for goal in ((12, 17), (13, 16), (16, 13)):
            route = w.routes[1].route((15.5, 11.5), goal, "land", 0)
            length = sum(map(dist, [(15.5, 11.5), *route[:-1]], route))
            self.assertEqual(self.ask(w, goal)[1], int(length+.5))

    def test_queries_share_one_overlay_and_leave_site_selection_alone(self):
        w = self.world(systems={"construction": {}})
        w.spawn(1, "villager", (10.5, 10.5))
        build = "(defrule (true) => (up-build place-normal 0 c: house) (disable-self))"
        built = []

        class Counted(KnownRoutes):
            def __init__(self, *args):
                built.append(args[0].tick)
                super().__init__(*args)

        with patch("sim.per.host_points.KnownRoutes", Counted):
            plain, asked = self.ai(w, build), self.ai(w, query(MILITIA, (23, 11), build=build))
            orders = plain(w.observe(1))
            self.assertEqual(built, [])
            self.assertEqual([o.verb for o in orders], ["build"])
            self.assertEqual(asked(w.observe(1)), orders)
            # Two actions and two facts, then a new scan with a new View.
            self.assertEqual(built, [0])
            w.step()
            asked(w.observe(1))
            self.assertEqual(built, [0, 1])
