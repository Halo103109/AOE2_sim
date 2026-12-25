"""Workers are sent only to sites they can walk to, and leave a site that has become shut.

Every scene is small, public and mirrored for the second seat. A ring of cells around one
site is cliff, own wall or trees. The policy sees only its View. The referee builds and
checks the scenes, and never tells the policy what it finds.
"""
from __future__ import annotations

from copy import deepcopy
from functools import wraps
import json
from math import floor
import os
from pathlib import Path
import random
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import summarize
from sim.economy import audit
from sim.match import Match, openings
from sim.per import Seat, host_snapshot, parse
from sim.per.controller import Controller
from sim.per.host_controller import HostController
from sim.reach import Attempts, Reach, Regions, _gap, held_up, settings
from sim.session import Session, codec, graph
from sim.settlement import Governor
from sim.studio.activity import rows as activity_rows, witness
from sim.tests.test_host_vm import script

ROOT = Path(__file__).resolve().parents[2]
W, H = 48, 30
NEAR, FAR = (19.5, 7.5), (30.5, 22.5)
RING = [(x, y) for y in range(4, 11) for x in range(16, 23) if x in (16, 22) or y in (4, 10)]
GAP = (22, 7)
RULES = Rules.load()


def legacy():
    """The same opening without the new setting, as in every recording made before it."""
    book = deepcopy(openings())
    del book["economy"]["gather_access"]
    return book


class Scene:
    """One seat's economy on either side of the map, given in the first seat's frame."""

    def __init__(self, ring="", *, seat=1, gap=False, book=None, crew=None, nodes=None, stock=(0,) * 4,
                 base=(10, 15), depot=True, size=(W, H), cells=RING, hidden=(), policy=True, systems=None, team=None):
        self.seat, self.width, self.foe = seat, size[0], 3 - seat
        self.facing = 1 if seat == 1 else -1
        cells = [c for c in cells if not (gap and c == GAP)] if ring else []
        rows = [["."] * size[0] for _ in range(size[1])]
        if ring == "cliff":
            for x, y in cells:
                rows[y][x if seat == 1 else size[0] - 1 - x] = "#"
        self.rows = ["".join(r) for r in rows]
        slots = [Slot(n, stock=stock if n == seat else (0,) * 4, age=2, cap=60,
                      facing=1 if n == 1 else -1, team=team) for n in (1, 2)]
        grid = Grid(self.rows)
        if ring == "forest":     # obstacles that are in no View at all
            grid.set_forest([(x if seat == 1 else size[0] - 1 - x, y) for x, y in cells])
        self.w = World(grid, slots, rules=RULES, hz=2, trace=True, limit_s=2000, systems=systems)
        self.home = self.at(*base)
        if depot:
            self.w.spawn(seat, "town_center", self.home)
        self.w.spawn(self.foe, "house", self.at(size[0] - 3, size[1] - 2))
        self.walls = {}
        if ring == "wall":
            self.shut(cells)
        self.trees = [self.w.resource("wood", self.at(x + .5, y + .5), 40, blocks=True) for x, y in cells
                      ] if ring == "trees" else []
        nodes = nodes or {"near": ("wood", NEAR, 400), "far": ("wood", FAR, 400)}
        self.nodes = {k: self.w.resource(kind, self.at(*p), n) for k, (kind, p, n) in nodes.items()}
        self.crew = [self.w.spawn(seat, "villager", self.at(*p))
                     for p in crew or [(14.5, 13.5 + i) for i in range(3)]]
        # Somebody has seen every site once. Later sight is that of the workers alone.
        scouts = [self.w.spawn(seat, "scout", self.at(x, y + 1.2)) for _, (x, y), _ in nodes.values()]
        self.w.step()
        self.w._refresh()
        for u in scouts:
            self.w.kill(self.w.units[u], 0)
        # Built after that look, so this seat does not know about them.
        for x, y in hidden:
            self.w.spawn(self.foe, "wall", self.at(x + .5, y + .5))
        self.bot = Governor(self.rows, RULES, book or openings(), "balanced", self.home,
                            [self.at(size[0] - 3, size[1] - 2)], 60, self.facing) if policy else None
        self.orders = []

    def at(self, x, y):
        return (x, y) if self.seat == 1 else (self.width - x, y)

    def shut(self, cells):
        for x, y in cells:
            self.walls[x, y] = self.w.spawn(self.seat, "wall", self.at(x + .5, y + .5))

    def open(self, cell):
        self.w.kill(self.w.units[self.walls.pop(cell)], 0)

    def key(self, name):
        return self.w.resource_handle(self.seat, self.nodes[name])

    def run(self, seconds, *, bot=None, every=6, watch=None, check=True):
        bot = bot or self.bot
        for _ in range(round(seconds * self.w.hz)):
            if bot and self.w.tick % every == 1:
                view = self.w.observe(self.seat)
                batch = tuple(bot(view))
                receipts = self.w.issue({self.seat: batch})
                if hasattr(bot, "acknowledge"):
                    bot.acknowledge(view.tick, receipts)
                self.orders += [(self.w.tick, o) for o in batch if o.actor in self.crew]
            self.w.step()
            if watch:
                watch(self)
        if check:
            audit(self.w)
        return self

    def tasks(self):
        names = {v: k for k, v in self.nodes.items()}
        return [names.get(self.w.units[u].order.target, "tree") if self.w.units[u].order.verb == "gather"
                else self.w.units[u].order.verb for u in self.crew]

    def deliveries(self):
        return sum(e["event"] == "delivery" for e in self.w.events)

    def left(self, name):
        return self.w.nodes[self.nodes[name]].amount

    def gathers(self):
        return [(t, o.actor, o.target) for t, o in self.orders if o.verb == "gather"]


def mirrored(test):
    """Run a scene from the left and from the right."""
    @wraps(test)
    def both(self):
        for seat in (1, 2):
            with self.subTest(seat=seat):
                test(self, seat)
    return both


class SelectionTests(unittest.TestCase):
    @mirrored
    def test_open_and_gapped_sites_play_exactly_as_before(self, seat):
        for ring in ({}, dict(ring="cliff", gap=True)):
            old = Scene(seat=seat, book=legacy(), **ring).run(300)
            new = Scene(seat=seat, **ring).run(300)
            self.assertGreaterEqual(old.deliveries(), 9)
            self.assertEqual((old.w.checksum(), old.w.events), (new.w.checksum(), new.w.events))
            self.assertEqual(old.left("far"), 400)

    def test_a_shut_near_site_is_passed_over_for_the_far_one(self):
        ends = []
        for seat in (1, 2):
            old = Scene("cliff", seat=seat, book=legacy()).run(300)
            self.assertEqual((old.deliveries(), old.left("near"), old.left("far")), (0, 400, 400))
            self.assertEqual(old.w.counts["blocked"], 3)        # each worker, once
            new = Scene("cliff", seat=seat).run(300)
            self.assertGreaterEqual(new.deliveries(), 9)
            self.assertEqual(new.left("near"), 400)
            self.assertLess(new.left("far"), 320)
            self.assertEqual(new.w.counts["blocked"], 0)
            self.assertNotIn(new.key("near"), [target for _, _, target in new.gathers()])
            ends.append((new.deliveries(), new.left("far"), [(t, o.verb) for t, o in new.orders]))
        self.assertEqual(*ends)

    @mirrored
    def test_another_place_and_another_size(self, seat):
        ring = [(x, y) for y in range(23, 30) for x in range(9, 16) if x in (9, 15) or y in (23, 29)]
        args = dict(seat=seat, size=(52, 36), base=(8, 14), cells=ring,
                    crew=[(9.5 + i, 18.5) for i in range(3)],
                    nodes={"near": ("wood", (12.5, 26.5), 400), "far": ("wood", (27.5, 8.5), 400)})
        old = Scene("cliff", book=legacy(), **args).run(200)
        new = Scene("cliff", **args).run(200)
        self.assertEqual(old.deliveries(), 0)
        self.assertGreaterEqual(new.deliveries(), 5)
        self.assertEqual((new.left("near"), new.left("far") < 400), (400, True))

    @mirrored
    def test_the_same_site_for_a_worker_inside_and_one_outside(self, seat):
        s = Scene("cliff", seat=seat, crew=[(18.5, 5.5), (14.5, 14.5)]).run(6)
        self.assertEqual(s.tasks(), ["near", "far"])
        # The load of the inner one can never be delivered. It keeps it and stays on its task.
        s.run(150)
        inner, outer = (s.w.units[u] for u in s.crew)
        self.assertEqual((inner.cargo, inner.returning, s.tasks()), (10, True, ["near", "far"]))
        self.assertEqual(s.left("near"), 390)
        self.assertGreaterEqual(s.deliveries(), 1)
        self.assertEqual(outer.blocked, 0)

    @mirrored
    def test_work_out_of_reach_is_not_counted_as_work(self, seat):
        """Wood is shut, so the wood share must not leave workers idle beside open food."""
        s = Scene("cliff", seat=seat, nodes={"near": ("wood", NEAR, 400), "food": ("food", FAR, 400)})
        s.run(120)
        self.assertEqual(s.tasks(), ["food"] * 3)
        self.assertGreater(s.w.players[seat].stock[0], 0)

    @mirrored
    def test_an_unseen_wall_changes_no_decision(self, seat):
        """The way to the far site is walled off by the enemy, out of sight."""
        hidden = [(x, y) for y in range(19, 27) for x in range(27, 35)
                  if x in (27, 34) or y in (19, 26)]
        plain, walled = (Scene("cliff", seat=seat, hidden=h) for h in ((), hidden))
        for s in (plain, walled):
            s.run(6)
        self.assertFalse([u for u in walled.w.observe(seat).visible if u.kind == "wall"])
        self.assertEqual(plain.orders, walled.orders)
        self.assertEqual(plain.bot.attempts, walled.bot.attempts)
        self.assertEqual(walled.tasks(), ["far"] * 3)


class ChangeTests(unittest.TestCase):
    @mirrored
    def test_a_way_that_closes_and_opens_again(self, seat):
        s = Scene(seat=seat).run(3)
        self.assertEqual(s.tasks(), ["near"] * 3)
        s.shut(RING)
        shut = s.w.tick
        s.run(9)
        self.assertEqual(s.tasks(), ["far"] * 3)
        moved = [t for t, _, target in s.gathers() if target == s.key("far")]
        self.assertLessEqual(max(moved) - shut, 12)      # within two decisions
        s.open(GAP)
        count = len(s.gathers())
        s.run(120)
        # An opened site is a candidate again, but no reason to turn around.
        self.assertEqual((s.tasks(), len(s.gathers())), (["far"] * 3, count))
        fresh = s.w.spawn(seat, "villager", s.at(24.5, 7.5))
        s.crew.append(fresh)
        s.run(6)
        self.assertEqual(s.tasks()[-1], "near")

    @mirrored
    def test_no_other_site_means_one_calm_wait_and_an_automatic_restart(self, seat):
        only = {"near": ("wood", NEAR, 400)}
        s = Scene(seat=seat, nodes=only).run(3)
        s.shut(RING)
        orders = list(s.orders)
        s.run(120)
        self.assertEqual((s.orders, s.tasks()), (orders, ["near"] * 3))
        self.assertEqual(s.bot.attempts.waiting, dict.fromkeys(s.crew, "unreachable"))
        self.assertGreaterEqual(s.bot.attempts.counts["waiting"], 3 * 19)
        self.assertEqual([held_up(s.w, s.w.units[u]) for u in s.crew], ["site"] * 3)
        self.assertEqual(s.deliveries(), 0)
        s.open(GAP)
        s.run(90)
        self.assertGreaterEqual(s.deliveries(), 2)
        self.assertEqual((s.orders, s.bot.attempts.waiting), (orders, {}))
        # Never sent there in the first place: idle, and again without repeated commands.
        t = Scene("cliff", seat=seat, nodes=only).run(60)
        self.assertEqual((t.orders, t.tasks()), ([], ["idle"] * 3))
        self.assertEqual(t.bot.attempts.waiting, dict.fromkeys(t.crew, "unreachable"))

    @mirrored
    def test_a_worker_moved_a_moment_ago_is_left_alone(self, seat):
        s = Scene("wall", seat=seat, gap=True).run(6)
        s.shut([GAP])
        s.run(6)
        self.assertEqual(s.tasks(), ["far"] * 3)
        first = s.gathers()[-1][0]
        # Now the far site shuts and the near one opens, as fast as decisions are made.
        s.shut([(x, y) for x in range(27, 35) for y in range(19, 27) if x in (27, 34) or y in (19, 26)])
        s.open(GAP)
        s.run(12)
        again = [t for t, _, target in s.gathers() if target == s.key("near") and t > first]
        self.assertEqual(s.tasks(), ["near"] * 3)
        self.assertGreaterEqual(min(again) - first, 9 * s.w.hz)

    @mirrored
    def test_a_used_up_site_is_followed_by_a_reachable_one(self, seat):
        s = Scene("cliff", seat=seat, crew=[(14.5, 14.5)], nodes={
            "near": ("wood", NEAR, 400), "small": ("wood", (14.5, 20.5), 12), "far": ("wood", FAR, 400)})
        s.run(150)
        self.assertEqual((s.left("small"), s.left("near"), s.tasks()), (0, 400, ["far"]))
        self.assertGreaterEqual(s.deliveries(), 2)


class GateTests(unittest.TestCase):
    """Houses serve as gates here: the reference rules have none."""
    CELLS = [c for c in RING if c not in ((22, 6), (22, 7))]

    def scene(self, seat, keeper):
        book = dict(openings(), systems={"relations": {"gates": ["house"]}})
        s = Scene("wall", seat=seat, cells=self.CELLS, team=5, systems=book["systems"], book=book)
        gate = s.w.spawn(seat if keeper == "own" else s.foe, "house", s.at(23, 7))
        return s, gate

    @mirrored
    def test_an_own_gate_counts_as_a_way_only_while_unlocked(self, seat):
        s, gate = self.scene(seat, "own")
        s.w.issue({seat: [Order(gate, "gate_lock")]})
        s.w.step()      # permissions change at the end of a tick
        s.run(6)
        self.assertEqual(s.tasks(), ["far"] * 3)
        s, gate = self.scene(seat, "own")
        s.run(6)
        self.assertEqual(s.tasks(), ["near"] * 3)
        s.w.issue({seat: [Order(gate, "gate_lock")]})
        s.run(6)
        self.assertEqual(s.tasks(), ["far"] * 3)

    @mirrored
    def test_a_partners_gate_is_tried_and_a_closed_one_is_left(self, seat):
        for allowed in (True, False):
            s, gate = self.scene(seat, "partner")
            if allowed:
                s.w.issue({s.foe: [Order(gate, "gate_allow", seat)]})
                s.w.step()
            # The audit does not know gates, so it would refuse a worker who is just passing one.
            s.run(60, check=False)
            self.assertEqual((s.tasks(), s.bot.attempts.blocking),
                             (["near"] * 3, False) if allowed else (["far"] * 3, True))


class LoadTests(unittest.TestCase):
    def shut_in(self, s, load, returning):
        """Give the first worker a really gathered load, then close the ring behind it."""
        u = s.w.units[s.crew[0]]
        s.w.issue({s.seat: [Order(u.id, "gather", s.key("near"))]})
        while u.cargo < load:
            s.w.step()
        if returning:
            self.assertEqual(u.cargo, 10)
        return u

    @mirrored
    def test_a_full_load_is_never_reassigned(self, seat):
        s = Scene("cliff", seat=seat, crew=[(18.5, 5.5)])
        u = self.shut_in(s, 10, True)
        before = s.w.players[seat].stock[:]
        s.run(90)
        self.assertEqual((u.order.target, u.cargo, s.orders), (s.nodes["near"], 10, []))
        self.assertEqual((s.deliveries(), s.w.players[seat].stock), (0, before))
        self.assertEqual(held_up(s.w, u), "depot")
        stuck = summarize(s.w)["players"][str(seat)]["idle_and_stuck"]
        self.assertEqual((stuck["end_stranded_gatherer_ids"], stuck.get("end_unreachable_gatherers", 0),
                          stuck.get("end_loads_without_depot", 0)), ([u.id], 0, 0))

    @mirrored
    def test_no_drop_off_keeps_the_load_and_says_so(self, seat):
        s = Scene(seat=seat, depot=False, crew=[(18.5, 6.5)])
        u = self.shut_in(s, 10, True)
        count = dict(s.w.counts)
        s.run(60)
        self.assertEqual((u.cargo, s.deliveries(), s.orders), (10, 0, []))
        self.assertEqual({k: s.w.counts[k] for k in count if k != "accepted"},
                         {k: n for k, n in count.items() if k != "accepted"})
        self.assertEqual(held_up(s.w, u), "no_depot")
        stuck = summarize(s.w)["players"][str(seat)]["idle_and_stuck"]
        self.assertEqual((stuck["end_load_without_depot_ids"], stuck.get("end_unreachable_gatherers", 0)), ([u.id], 0))

    @mirrored
    def test_part_of_a_load_goes_on_with_the_same_resource(self, seat):
        """Pushed out of a site that then shuts: 4 wood stay in hand, also with gold nearer."""
        nodes = {"near": ("wood", NEAR, 400), "gold": ("gold", (14.5, 21.5), 400), "far": ("wood", FAR, 400)}
        for kinds, goal in ((nodes, "far"), ({k: nodes[k] for k in ("near", "gold")}, "gold")):
            s = Scene("wall", seat=seat, gap=True, crew=[(18.5, 6.5)], nodes=kinds)
            u = self.shut_in(s, 4, False)
            u.x, u.y = s.at(15.5, 19)
            s.shut([GAP])
            s.run(3)
            self.assertEqual((s.tasks(), u.cargo, u.cargo_kind), ([goal], 4, "wood"))
            s.run(90)
            first = next(e for e in s.w.events if e["event"] == "delivery")
            # The same resource fills the load up. Another one is started after delivering it.
            self.assertEqual((first["resource"], first["amount"]), ("wood", 10 if goal == "far" else 4))


class LearningTests(unittest.TestCase):
    @mirrored
    def test_trees_that_turn_out_to_stand_in_the_way(self, seat):
        """A View does not say which trees have a trunk. One wasted attempt teaches it."""
        nodes = {"near": ("gold", NEAR, 400), "far": ("gold", FAR, 400)}
        old = Scene("trees", seat=seat, nodes=nodes, book=legacy(), crew=[(14.5, 13.5)])
        s = Scene("trees", seat=seat, nodes=nodes, crew=[(14.5, 13.5)])
        for scene in (old, s):      # gold only, so that nobody cuts a way in
            scene.book = scene.bot.book = deepcopy(scene.bot.book)
            scene.book["labor"] = [[0, 0, 1, 0]] * 4
            scene.run(60)
        self.assertEqual((old.tasks(), old.deliveries()), (["near"], 0))
        self.assertEqual((s.tasks(), s.bot.attempts.blocking, s.bot.attempts.counts["stalled"]),
                         (["far"], True, 1))
        tried = [t for t, _, target in s.gathers() if target == s.key("near")]
        left = [t for t, _, target in s.gathers() if target == s.key("far")]
        self.assertLessEqual(left[0] - tried[0], (9 + 3) * s.w.hz)
        # The next worker from the same area does not have to find out again.
        s.crew.append(s.w.spawn(seat, "villager", s.at(14.5, 14.5)))
        s.run(9)
        self.assertEqual((s.tasks(), s.bot.attempts.counts["stalled"]), (["far"] * 2, 1))
        # One inside the trees can walk to it and is not affected by that memory.
        s.crew.append(s.w.spawn(seat, "villager", s.at(18.5, 5.5)))
        s.run(9)
        self.assertEqual(s.tasks(), ["far", "far", "near"])

    @mirrored
    def test_an_obstacle_without_any_known_cause(self, seat):
        s = Scene("forest", seat=seat).run(30)
        self.assertEqual((s.tasks(), s.bot.attempts.counts["stalled"]), (["far"] * 3, 3))
        self.assertFalse(s.bot.attempts.blocking)       # says nothing about trees or gates
        moved = [t for t, _, target in s.gathers() if target == s.key("far")]
        self.assertLessEqual(max(moved), 1 + (9 + 3) * s.w.hz)
        s.run(120)
        self.assertEqual((s.tasks(), len(s.gathers())), (["far"] * 3, 6))
        self.assertGreater(s.deliveries(), 0)

    @mirrored
    def test_waiting_in_a_crowd_is_no_obstacle(self, seat):
        s = Scene(seat=seat, crew=[(13.5 + i % 4, 12.5 + i // 4) for i in range(12)],
                  nodes={"near": ("wood", NEAR, 4000)})
        old = deepcopy(s)
        old.bot.gather_access = None
        s.run(90), old.run(90)
        self.assertEqual((s.bot.attempts.counts["stalled"], s.bot.attempts.failed), (0, {}))
        self.assertEqual((s.w.checksum(), s.w.events), (old.w.checksum(), old.w.events))

    def test_areas_agree_with_the_route_search_of_the_engine(self):
        rng = random.Random(82)
        for _ in range(60):
            w, h = rng.randint(4, 12), rng.randint(4, 12)
            rows = tuple("".join(rng.choices(".~#=", (8, 3, 4, 1), k=w)) for _ in range(h))
            closed = frozenset((rng.randrange(w), rng.randrange(h)) for _ in range(rng.randint(0, w * h // 6)))
            grid = Grid(rows)
            grid.solid = dict.fromkeys(closed, 1)
            for medium in ("land", "water"):
                areas = Regions(rows, closed, medium)
                for _ in range(12):
                    a = rng.uniform(0, w - .01), rng.uniform(0, h - .01)
                    b, r = (rng.randrange(w) + .5, rng.randrange(h) + .5), rng.choice((1, 2, 2.5))
                    if not grid.allows(a, medium):
                        continue
                    ours = (not areas.start(a).isdisjoint(areas.near(b, r))
                            or _gap(floor(a[0]), floor(a[1]), b) <= r)
                    self.assertEqual(ours, bool(grid.route(a, b, medium, r)), (rows, closed, medium, a, b, r))


class ScriptTests(unittest.TestCase):
    PER = "(defrule (true) => (set-strategic-number sn-wood-gatherer-percentage 100))"

    def seat_of(self, s):
        return Seat(s.seat, s.rows, {s.seat: s.home, s.foe: s.at(W - 3, H - 2)}, facing=s.facing)

    def small(self, s, book=None):
        return Controller(parse(self.PER), self.seat_of(s), rules=RULES, book=book)

    def host(self, s, book=None, *, text=None):
        return HostController(script(text or self.PER), self.seat_of(s), rules=RULES, book=book,
                              auto_gather=True)

    @mirrored
    def test_both_script_helpers_use_the_reachable_site(self, seat):
        for make in (self.small, self.host):
            old = Scene("cliff", seat=seat, policy=False)
            old.run(150, bot=make(old, legacy()))
            self.assertEqual((old.deliveries(), old.tasks()), (0, ["near"] * 3))
            new = Scene("cliff", seat=seat, policy=False)
            new.run(150, bot=make(new))
            self.assertGreaterEqual(new.deliveries(), 3)
            self.assertEqual((new.tasks(), new.left("near")), (["far"] * 3, 400))

    @mirrored
    def test_the_helpers_take_their_own_workers_off_a_shut_site(self, seat):
        for make in (self.small, self.host):
            s = Scene("wall", seat=seat, gap=True, policy=False)
            bot = make(s)
            s.run(6, bot=bot)
            self.assertEqual(s.tasks(), ["near"] * 3)
            s.shut([GAP])
            s.run(6, bot=bot)
            self.assertEqual(s.tasks(), ["far"] * 3)
            self.assertEqual(bot.support.attempts.counts["reassigned"], 3)

    @mirrored
    def test_a_command_of_the_script_itself_is_never_overridden(self, seat):
        """The script sends everybody to the shut site once. The helper is on, and leaves it so."""
        s = Scene("cliff", seat=seat, policy=False)
        text = self.PER + """
            (defrule (true) => (up-full-reset-search) (up-find-local c: villager c: 3)
              (up-filter-status c: status-ready c: list-active)
              (up-find-resource c: wood c: 1) (up-target-objects 0 action-default -1 -1) (disable-self))"""
        bot = self.host(s, text=text)
        s.run(60, bot=bot)
        self.assertEqual(s.tasks(), ["near"] * 3)
        self.assertEqual({o.target for _, o in s.orders}, {s.key("near")})
        self.assertEqual(len(s.orders), 3)
        self.assertEqual(bot.support.attempts.counts["reassigned"], 0)
        self.assertEqual([held_up(s.w, s.w.units[u]) for u in s.crew], ["site"] * 3)

    @mirrored
    def test_the_pass_between_scans_only_chooses_reachable_sites_for_idle_workers(self, seat):
        s = Scene("cliff", seat=seat, policy=False, nodes={"near": ("wood", NEAR, 400)})
        bot = self.host(s)
        s.run(6, bot=bot)
        self.assertEqual(s.orders, [])
        node = s.w.resource("wood", s.at(12.5, 20.5), 400)
        before = deepcopy(bot.support.attempts)
        orders = bot.allocate_idle(s.w.observe(seat))
        self.assertEqual({(o.verb, o.target) for o in orders}, {("gather", s.w.resource_handle(seat, node))})
        self.assertEqual((len(orders), bot.support.attempts), (3, before))


def walled(config, *, seed, rules, reverse):
    """Session factory: both seats play the scene, with or without the setting."""
    book = openings() if config["access"] else legacy()
    grid = Grid(Scene("cliff", policy=False).rows)
    w = World(grid, [Slot(1, stock=(0,) * 4, facing=1), Slot(2, stock=(0,) * 4, facing=-1)],
              seed=seed, rules=rules, hz=2, trace=True, limit_s=600)
    w.spawn(1, "town_center", (10, 15))
    w.spawn(2, "house", (45, 28))
    for x, y in (NEAR, FAR):
        w.resource("wood", (x, y), 400)
        w.spawn(1, "scout", (x + 1.2, y + 1.2))
    for i in range(3):
        w.spawn(1, "villager", (14.5, 13.5 + i))
    return w, {1: Governor(grid.rows, rules, book, "balanced", (10, 15), [(45, 28)], 60, 1)}


LOAD = """
import sys
from sim.session import Session
from sim.tests.test_gather_access import FACTORIES
s = Session.load(sys.argv[1], factories=FACTORIES)
while s.tick < 240:
    s.step()
print(s.checksum, s._world.checksum())
"""
FACTORIES = {"walled": walled}


class StateTests(unittest.TestCase):
    def play(self, access=True, until=240, session=None):
        s = session or Session.create("walled", {"access": access}, seed=4, interval=3, manual=(),
                                      factories=FACTORIES)
        while s.tick < until:
            s.step()
        return s

    def test_save_fork_and_a_new_process_continue_identically(self):
        straight = self.play()
        self.assertGreater(straight._world.counts["delivery"], 0)
        self.assertEqual(straight.checksum, self.play().checksum)       # same seed, same record
        half = self.play(until=60)
        self.assertTrue(half._native[1].attempts.counts is not None)
        fork = self.play(session=half.fork())
        with TemporaryDirectory() as folder:
            path = Path(folder) / "half.json"
            half.save(path)
            loaded = self.play(session=Session.load(path, factories=FACTORIES))
            env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONHASHSEED="77")
            other = subprocess.run([sys.executable, "-B", "-c", LOAD, str(path)], env=env, cwd=ROOT,
                                   capture_output=True, text=True, timeout=60, check=True)
        self.assertEqual({straight.checksum}, {fork.checksum, loaded.checksum, other.stdout.split()[0]})
        self.assertEqual([f["checkpoint"] for f in straight._log], [f["checkpoint"] for f in loaded._log])
        self.assertEqual(other.stdout.split()[1], straight._world.checksum())

    def test_a_book_without_the_setting_keeps_its_old_recording(self):
        old = self.play(False)
        self.assertEqual((old._world.counts["delivery"], old._native[1].attempts), (0, None))
        again = Session.loads(old.dumps(), factories=FACTORIES)
        self.assertEqual(again.checksum, old.checksum)

    def test_the_memory_survives_the_state_table(self):
        """Used by script snapshots and by Studio restore points."""
        s = Scene("trees", crew=[(14.5, 13.5)], nodes={"near": ("gold", NEAR, 400), "far": ("gold", FAR, 400)})
        s.bot.book = dict(deepcopy(s.bot.book), labor=[[0, 0, 1, 0]] * 4)
        s.run(30)
        self.assertTrue(s.bot.attempts.failed)
        options = dict(classes=host_snapshot.CLASSES, inputs={"rules": s.w.rules, "own": RULES})
        table = json.loads(codec.encode(graph.dump([s.w, s.bot], **options)))
        world, bot = graph.load(table, **options)
        self.assertIsInstance(bot.attempts, Attempts)
        self.assertEqual(bot.attempts, s.bot.attempts)
        copy = Scene.__new__(Scene)
        copy.__dict__.update(s.__dict__, w=world, bot=bot, orders=list(s.orders))
        s.run(45), copy.run(45)
        self.assertEqual((s.w.checksum(), s.w.events, s.orders), (copy.w.checksum(), copy.w.events, copy.orders))

    def test_watching_changes_nothing_and_names_the_cause(self):
        for access in (False, True):
            book = openings() if access else legacy()
            plain, seen = (Scene("cliff", book=book) for _ in range(2))
            plain.run(60)
            tracks, shown = {}, {}
            for _ in range(120):
                if seen.w.tick % 6 == 1:
                    seen.w.issue({1: seen.bot(seen.w.observe(1))})
                with witness(seen.w, tracks):
                    seen.w.step()
                shown = activity_rows(seen.w, tracks, 1)
                summarize(seen.w)
            self.assertEqual((plain.w.checksum(), plain.w.events), (seen.w.checksum(), seen.w.events))
            self.assertEqual([shown[u].get("why") for u in seen.crew], [None if access else "site"] * 3)
            report = summarize(seen.w)
            for tables in (report["players"], report["teams"]):
                stuck = [t["idle_and_stuck"] for t in tables.values()]
                self.assertEqual(sum(t.get("end_unreachable_gatherers", 0) for t in stuck), 0 if access else 3)
                self.assertEqual(sum(t["end_stranded_gatherers"] for t in stuck), 0)

    def test_settings(self):
        self.assertIsNone(settings({}))
        self.assertEqual(settings({"gather_access": {"stall_s": 4}}), dict(stall_s=4, retry_s=60, cooldown_s=9))
        for bad in (None, True, [], {"stall": 3}, {"stall_s": 0}, {"retry_s": "9"}, {"cooldown_s": True}):
            with self.assertRaises(ValueError):
                settings({"gather_access": bad})


if __name__ == "__main__":
    unittest.main()
