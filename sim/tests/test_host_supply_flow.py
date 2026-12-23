"""Gathering from the first order to the last delivery while supplies change.

Seat 1 is driven only by its script, the gathering helper and the pass between
scans. Everything else that changes the map is a real order from seat 2. What
seat 1 may know is always read from its own View, never from World.nodes.
"""
from collections import Counter
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.tests.test_host_vm import script


HOME, AWAY = (8, 10), (50, 20)
CENTERS = [(1, "town_center", HOME), (2, "town_center", AWAY)]
CREW = [(1, "villager", (11.5 + i, 8.5)) for i in range(3)] + [(1, "villager", (11.5, 9.5))]
WOOD = "(defrule (true) => (set-strategic-number sn-wood-gatherer-percentage 100))\n"
FIRST = ("wood", (12.5, 6.5), 40)


def scout_to(x, y, after):
    """The only unit steering in the scripts: one real scout move."""
    return f"""
(defrule (game-time >= {after}) => (up-full-reset-search)
  (up-find-local c: scout-cavalry-line c: 1) (up-set-target-object 1 c: 0)
  (set-goal 60 {x}) (set-goal 61 {y}) (up-target-point 60 action-move -1 -1) (disable-self))
"""


def barrier(x, gap):
    """Cliffs across the whole map with one open tile, to be filled by a wall."""
    return ["".join("#" if i == x and j != gap else "." for i in range(60)) for j in range(30)]


class Camp:
    def __init__(self, units, nodes, source, *, rows=None, every=4, stock=(0, 0, 0, 0)):
        grid = Grid(rows) if rows else Grid.plain(60, 30)
        self.w = w = World(grid, [Slot(1, stock=stock, cap=40), Slot(2, cap=40)], hz=2, limit_s=900)
        self.ids = [w.spawn(*u) for u in units]
        self.nodes = [w.resource(*n) for n in nodes]
        self.ai = HostController(script(source), Seat(1, grid.rows, {1: HOME, 2: AWAY}, cap=40),
                                 rules=w.rules, auto_gather=True)
        self.every = every
        self.log = []  # (tick, issued by a scan, order, receipt)
        self.loaded = Counter()  # (worker, site position) -> amount put into cargo
        self.walked = Counter()
        self.idle = Counter()
        self.view = w.observe(1)

    def step(self, enemy=()):
        w, tick, view = self.w, self.w.tick, self.view
        scan = tick % self.every == 0
        orders = self.ai(view) if scan else self.ai.allocate_idle(view)
        rows = [r for r in w.issue({1: orders, 2: enemy}) if r[0] == 1]
        if scan:
            self.ai.acknowledge(tick, rows)
        self.log += [(tick, scan, o, r[2]) for o, r in zip(orders, rows, strict=True)]
        w.step()
        audit(w)
        old = {u.id: u for u in view.own if u.kind == "villager"}
        self.view = w.observe(1)
        sites = {r[0]: r[2] for r in self.view.resources}
        for u in self.view.own:
            if u.id not in old:
                continue
            before = old[u.id]
            self.walked[u.id] += abs(u.pos[0] - before.pos[0]) + abs(u.pos[1] - before.pos[1])
            self.idle[u.id] += u.order.verb == "idle"
            if u.cargo > before.cargo:
                self.loaded[u.id, sites[u.order.target]] += u.cargo - before.cargo

    def until(self, done, limit):
        while not done():
            if self.w.tick >= limit:
                raise AssertionError(f"nothing happened by tick {limit}")
            self.step()
        return self.w.tick

    def run(self, ticks):
        for _ in range(ticks):
            self.step()

    def known(self, pos):
        """Remembered (amount, last seen tick), or None before the first sighting."""
        return next(((r[3], r[5]) for r in self.view.resources if r[2] == pos), None)

    def crew(self):
        return [u for u in self.view.own if u.kind == "villager"]

    def orders(self, pos):
        """Every gather order for one site, as (tick, scan, actor)."""
        handle = next((r[0] for r in self.view.resources if r[2] == pos), None)
        return [(t, scan, o.actor) for t, scan, o, _ in self.log
                if o.verb == "gather" and o.target == handle]

    def events(self, name, owner=1):
        own = {u.id for u in self.view.own}
        return [e for e in self.w.events if e["event"] == name
                and (e["actor"] in own) == (owner == 1)]

    def total(self, name):
        return sum(self.w.players[1].totals.get(name, ()))

    def cargo(self):
        return sum(u.cargo for u in self.crew())


class SupplyFlowTest(TestCase):
    def clean(self, camp):
        """No refusal, and every unit that left a site is banked or still carried."""
        self.assertEqual([r for *_, r in camp.log if r], [])
        self.assertEqual(camp.total("collected"), sum(camp.loaded.values()))
        self.assertEqual(camp.total("collected"), camp.total("delivered") + camp.cargo())

    def test_crew_moves_to_the_next_visible_site_and_keeps_delivering(self):
        second = (12.5, 13.5)
        camp = Camp(CENTERS + CREW, [FIRST, ("wood", second, 300)], WOOD, every=20)
        workers = camp.ids[2:]
        self.assertEqual(camp.known(second), (300, 0))
        camp.until(lambda: camp.known(FIRST[1])[0] == 0
                   and all(camp.loaded[w, second] >= 10 for w in workers), 400)
        gone = {e["actor"]: e["tick"] for e in camp.events("depleted")}
        moves = {actor: (tick, scan) for tick, scan, actor in camp.orders(second)}
        self.assertEqual(set(moves), set(workers))
        self.assertTrue(gone)  # the others leave earlier, when the remaining stock needs fewer hands
        for worker in workers:
            self.assertGreater(camp.walked[worker], 10)
            if worker in gone:  # taken over in the first observation after finishing
                self.assertEqual(moves[worker][0], gone[worker])
            self.assertLessEqual(camp.idle[worker], 1)
        self.assertIn(False, {scan for _, scan in moves.values()})  # the pass between scans worked
        self.assertEqual(sum(v for (_, p), v in camp.loaded.items() if p == FIRST[1]), 40)
        before = camp.total("delivered")
        camp.run(120)
        self.assertGreaterEqual(camp.total("delivered"), before + 40)
        self.assertEqual({e["actor"] for e in camp.events("delivery") if e["tick"] > 200}, set(workers))
        self.clean(camp)

    def test_unseen_site_is_used_only_after_a_real_scout_reveals_it(self):
        hidden = (24.5, 10.5)
        scout = [(1, "scout", (12.5, 3.5))]
        camp = Camp(CENTERS + CREW + scout, [FIRST, ("wood", hidden, 300)],
                    WOOD + scout_to(22, 8, 150))
        camp.run(300)
        self.assertIsNone(camp.known(hidden))
        self.assertEqual(camp.known(FIRST[1])[0], 0)
        self.assertEqual({u.order.verb for u in camp.crew()}, {"idle"})
        self.assertEqual(camp.total("delivered"), 40)
        last = max(t for t, *_ in camp.log)
        self.assertLess(last, 200)  # no repeated or guessed orders while nothing is known
        seen = camp.until(lambda: camp.known(hidden), 360)
        self.assertEqual(camp.orders(hidden), [])
        camp.step()
        self.assertEqual({(t, a) for t, _, a in camp.orders(hidden)}, {(seen, w) for w in camp.ids[2:6]})
        camp.until(lambda: camp.total("delivered") >= 80, 600)
        self.clean(camp)

    def test_site_that_just_left_sight_is_worked_from_memory(self):
        far = (24.5, 10.5)
        camp = Camp(CENTERS + CREW + [(1, "scout", (22.5, 8.5))], [FIRST, ("wood", far, 300)],
                    WOOD + scout_to(12, 3, 5))
        camp.until(lambda: camp.orders(far), 100)
        amount, seen = camp.known(far)
        self.assertEqual(amount, 300)
        self.assertLess(seen, camp.orders(far)[0][0])  # out of sight when the order was given
        camp.until(lambda: camp.known(far)[1] > seen, 200)  # the worker sees it on arrival
        camp.until(lambda: camp.total("delivered") >= 80, 500)
        self.assertGreater(sum(v for (_, p), v in camp.loaded.items() if p == far), 40)
        self.clean(camp)

    def test_site_emptied_in_the_fog_costs_a_trip_but_not_the_worker(self):
        stale, spare = (20., 10.5), (6.5, 18.)
        enemy = [(2, "lumber_camp", (23, 12))] + [(2, "villager", (21.5, 9.5 + i)) for i in range(3)]
        camp = Camp(CENTERS + CREW + [(1, "scout", (18.5, 8.5))] + enemy,
                    [("wood", FIRST[1], 80), ("wood", stale, 30), ("wood", spare, 200)],
                    WOOD + scout_to(6, 3, 1))
        handle = next(r[0] for r in camp.w.observe(2).resources if r[2] == stale)
        camp.step([Order(i, "gather", target=handle) for i in camp.ids[-3:]])
        camp.until(lambda: camp.orders(stale), 200)
        # The referee knows that the site is empty. The seat still remembers wood.
        self.assertEqual(camp.w.nodes[camp.nodes[1]].amount, 0)
        self.assertGreater(camp.known(stale)[0], 0)
        (sent, _, actor), = camp.orders(stale)
        camp.until(lambda: camp.known(stale)[0] == 0, sent + 40)
        self.assertEqual(camp.loaded[actor, stale], 0)
        camp.until(lambda: camp.loaded[actor, spare] >= 10, 400)
        self.assertEqual([(t, a) for t, _, a in camp.orders(stale)], [(sent, actor)])
        found = next(e["tick"] for e in camp.events("depleted") if e["actor"] == actor)
        self.assertEqual(next(t for t, _, a in camp.orders(spare) if a == actor), found)
        camp.until(lambda: any(e["actor"] == actor and e["tick"] > found for e in camp.events("delivery")), 460)
        self.clean(camp)

    def test_opening_a_wall_in_sight_restarts_the_waiting_crew(self):
        """The site behind the wall is the only one left. See the defect notes for a choice of sites."""
        behind = (16.5, 10.5)
        camp = Camp(CENTERS + CREW + [(2, "wall", (14.5, 10.5))], [FIRST, ("wood", behind, 300)],
                    WOOD, rows=barrier(14, 10))
        camp.run(240)
        self.assertEqual(camp.total("delivered"), 40)
        self.assertEqual(sum(camp.loaded[w, behind] for w in camp.ids[2:6]), 0)
        self.assertEqual({e["actor"] for e in camp.events("blocked")}, set(camp.ids[2:6]))
        spots, issued = {u.id: u.pos for u in camp.crew()}, len(camp.log)
        camp.run(20)
        self.assertEqual({u.id: u.pos for u in camp.crew()}, spots)
        camp.step([Order(camp.ids[-1], "retire")])
        camp.until(lambda: camp.total("delivered") >= 80, 460)
        self.assertEqual(len(camp.log), issued)  # the accepted orders resume by themselves
        self.assertEqual({w for w, p in camp.loaded if p == behind}, set(camp.ids[2:6]))
        self.clean(camp)

    def test_wall_opened_in_the_fog_stays_closed_until_seen(self):
        behind = (26.5, 10.5)
        camp = Camp(CENTERS + CREW + [(1, "scout", (22.5, 8.5)), (2, "wall", (24.5, 10.5))],
                    [FIRST, ("wood", behind, 300)],
                    WOOD + scout_to(12, 3, 5) + scout_to(21, 10, 180), rows=barrier(24, 10))
        camp.run(240)
        camp.step([Order(camp.ids[-1], "retire")])
        camp.run(100)
        wall = [m for m in camp.view.memory if m.kind == "wall"]
        self.assertEqual(len(wall), 1)
        self.assertNotIn(camp.ids[-1], camp.w.units)
        spots = {u.id: u.pos for u in camp.crew()}
        camp.step()
        self.assertEqual({u.id: u.pos for u in camp.crew()}, spots)
        camp.until(lambda: not any(m.kind == "wall" for m in camp.view.memory), 420)
        self.assertEqual({u.id: u.pos for u in camp.crew()}, spots)
        camp.until(lambda: camp.total("delivered") >= 80, 760)
        self.clean(camp)

    def test_losing_the_near_depot_lengthens_the_trip_without_losing_cargo(self):
        crew = [(1, "villager", (20.5 + i % 3, 8.5 + i // 3)) for i in range(4)]
        camp = Camp(CENTERS + crew + [(1, "lumber_camp", (24, 10)), (2, "ram", (30.5, 10.5))],
                    [("wood", (24.5, 7.5), 300)], WOOD)
        center, depot, ram = camp.ids[0], camp.ids[-2], camp.ids[-1]
        camp.until(lambda: camp.events("delivery"), 120)
        camp.step([Order(ram, "attack", target=depot)])
        lost = camp.until(lambda: depot not in camp.w.units, 300)
        carried, banked = camp.cargo(), camp.total("delivered")
        self.assertGreater(carried, 0)
        camp.until(lambda: {e["actor"] for e in camp.events("delivery") if e["tick"] >= lost}
                   == set(camp.ids[2:6]), lost + 160)
        trips = camp.events("delivery")
        self.assertEqual({e["target"] for e in trips if e["tick"] < lost}, {depot})
        self.assertEqual({e["target"] for e in trips if e["tick"] >= lost}, {center})
        self.assertGreaterEqual(camp.total("delivered"), banked + carried)
        self.assertEqual(sum(camp.idle.values()), 0)
        self.clean(camp)

    def test_without_any_depot_full_loads_wait_for_the_script_to_rebuild(self):
        rams = [(2, "ram", (8.5 + i, 12.5)) for i in range(3)]
        rebuild = """(defrule (game-time >= 150) (building-type-count lumber-camp == 0)
          (can-build lumber-camp) => (build lumber-camp) (disable-self))"""
        camp = Camp([(1, "lumber_camp", (9, 10)), CENTERS[1]] + CREW[:3] + rams,
                    [("wood", (12.5, 6.5), 300)], WOOD + rebuild, stock=(0, 100, 0, 0))
        camp.step([Order(i, "attack", target=camp.ids[0]) for i in camp.ids[-3:]])
        camp.until(lambda: camp.ids[0] not in camp.w.units, 60)
        camp.run(298 - camp.w.tick)
        self.assertEqual([u.cargo for u in camp.crew()], [10, 10, 10])
        self.assertEqual((camp.total("collected"), camp.total("delivered")), (30, 0))
        self.assertNotIn("build", {o.verb for _, _, o, _ in camp.log})  # the helper never builds
        camp.until(lambda: camp.total("delivered") >= 60, 500)
        first = {e["actor"]: e["amount"] for e in reversed(camp.events("delivery"))}
        self.assertEqual(first, dict.fromkeys(camp.ids[2:5], 10))  # including the builder's load
        self.clean(camp)

    def test_exhausted_supplies_end_quietly_with_everything_banked(self):
        gold = ("gold", (15.5, 10.5), 300)
        camp = Camp(CENTERS + CREW, [FIRST, ("wood", (12.5, 13.5), 30), gold], WOOD)
        camp.until(lambda: camp.total("delivered") == 70, 400)
        camp.step()
        self.assertEqual({(u.order.verb, u.cargo) for u in camp.crew()}, {("idle", 0)})
        issued, spots = len(camp.log), {u.id: u.pos for u in camp.crew()}
        camp.run(100)
        self.assertEqual(len(camp.log), issued)
        self.assertEqual({u.id: u.pos for u in camp.crew()}, spots)
        self.assertEqual(camp.known(gold[1])[0], 300)  # the script gives gold no share
        self.clean(camp)

    def test_workers_above_the_site_limit_stay_idle_beside_remaining_stock(self):
        crew = [(1, "villager", (11.5 + i % 4, 8.5 + i // 4)) for i in range(12)]
        for sites, busy in (([(12.5, 6.5)], 8), ([(12.5, 6.5), (12.5, 13.5)], 12)):
            with self.subTest(sites=len(sites)):
                camp = Camp(CENTERS + crew, [("wood", p, 300) for p in sites], WOOD)
                camp.run(100)
                verbs = Counter(u.order.verb for u in camp.crew())
                self.assertEqual(verbs["gather"], busy)
                self.assertEqual(verbs["idle"], 12 - busy)
                self.assertGreater(camp.total("delivered"), 0)
                self.clean(camp)
