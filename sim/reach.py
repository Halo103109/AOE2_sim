"""Which gathering sites a worker can walk to, judged only by what its own seat knows.

The seat's View gives the public terrain, its own structures and every remembered foreign
one. That is the same set of obstacles the engine plans this seat's routes with. Two things
are known without knowing whether they block: a wood node (some are trees with a trunk) and
a partner's gate (its lock is private). So there are two maps:

``wide``    certain obstacles only. A site out of reach here is out of reach for sure.
``narrow``  possible obstacles closed as well. A site in reach here can surely be reached.

Between the two the policy tries, and learns from a worker that does not get any closer.
Nothing here asks the referee, and nothing is drawn from a random stream.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from functools import lru_cache
from heapq import heappop, heappush
from math import floor, hypot, ulp
import re

from .map import CARDINAL, CELL_INSET, CELL_MAX, Grid, square_gap
from .rules import number

DEFAULTS = {"stall_s": 9, "retry_s": 60, "cooldown_s": 9}
_QUEUE = 1.     # tiles around a site where workers wait for each other
_RUN = re.compile(rb"\x01+")


def settings(economy):
    """Optional ``gather_access``. Without the key a book keeps the original assignment."""
    if "gather_access" not in economy:
        return None
    raw = economy["gather_access"]
    if type(raw) is not dict or set(raw) - set(DEFAULTS):
        raise ValueError(f"gather_access expects only {', '.join(DEFAULTS)}")
    return {k: number(raw.get(k, v), .001) for k, v in DEFAULTS.items()}


def _gap(x, y, point, half_side=0.):
    """Distance from the goal to the inside of a cell, as in ``Grid.route``."""
    px = min(x + CELL_MAX, max(x + CELL_INSET, point[0]))
    py = min(y + CELL_MAX, max(y + CELL_INSET, point[1]))
    if half_side:
        return square_gap((px, py), point, half_side)
    return hypot(point[0] - px, point[1] - py)


class Regions:
    """Connected walkable areas. A* takes a diagonal only past two open sides, so two cells
    have a route exactly when cardinal steps connect them."""

    def __init__(self, rows, closed, medium):
        grid = Grid(rows)
        grid.solid = dict.fromkeys(closed, 1)
        mask, width = bytes(grid.navigation_mask(medium)), grid.width
        parent, self.rows = [], []

        def root(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        above = []
        for y in range(grid.height):
            start = y * width
            runs = [(m.start() - start, m.end() - start, len(parent) + i)
                    for i, m in enumerate(_RUN.finditer(mask, start, start + width))]
            parent.extend(key for _, _, key in runs)
            i = j = 0
            while i < len(above) and j < len(runs):
                a, b = above[i], runs[j]
                if a[0] < b[1] and b[0] < a[1]:
                    x, z = sorted((root(a[2]), root(b[2])))
                    parent[z] = x
                if a[1] < b[1]:
                    i += 1
                else:
                    j += 1
            self.rows.append(([r[0] for r in runs], runs))
            above = runs
        self.names = [root(i) for i in range(len(parent))]
        self._near = {}

    def at(self, x, y):
        """Area of one cell, or None if it is closed or off the map."""
        if not 0 <= y < len(self.rows):
            return None
        starts, runs = self.rows[y]
        i = bisect_right(starts, x) - 1
        return self.names[runs[i][2]] if i >= 0 and x < runs[i][1] else None

    def around(self, cells):
        return frozenset(a for x, y in cells if (a := self.at(x, y)) is not None)

    def start(self, pos):
        """Areas a walker can step into. It may stand on a cell that has closed since."""
        x, y = floor(pos[0]), floor(pos[1])
        here = self.at(x, y)
        return (frozenset((here,)) if here is not None
                else self.around((x + dx, y + dy) for dx, dy in CARDINAL))

    def near(self, point, radius, *, half_side=0.):
        """Areas containing a possible terminal point for ``Grid.route``."""
        key = point, radius, half_side
        if key not in self._near:
            px, py = point
            extent = radius + half_side
            cells = []
            for y in range(floor(py - extent), floor(py + extent) + 1):
                for x in range(floor(px - extent), floor(px + extent) + 1):
                    if _gap(x, y, point, half_side) <= radius:
                        cells.append((x, y))
            self._near[key] = self.around(cells)
        return self._near[key]


@lru_cache(maxsize=48)
def _covered(places):
    """Cells below structures, given as (position, dimensions). They rarely change."""
    return frozenset(cell for pos, size in places for cell in Grid.footprint(pos, size))


@lru_cache(maxsize=48)
def regions(rows, closed, medium):
    """Pure function of public terrain and known obstacles, shared by seats, forks and steps.
    ``regions.cache_info().misses`` is the number of maps really scanned."""
    return Regions(rows, closed, medium)


def one_cell_wall(spec, rules):
    return (spec.name in ("palisade", "wall") and spec.medium == "land"
            and spec.dimensions == (1, 1) and spec.name not in rules.supplies)


def wall_work_limit(rows):
    # An exact .9 separation can land just above or below .9 when the
    # reflected position is rounded. Use one coordinate ULP for both sides
    # of the map, never the much larger pathfinding inset.
    return .9 + ulp(float(max(len(rows), len(rows[0]))))


def _can_work(areas, workers, point, limit, actor=None):
    for uid, pos, radius in workers:
        if actor is not None and uid != actor:
            continue
        # economy.plan checks separation *before* asking for a route.
        if square_gap(pos, point, .5) - radius <= limit:
            return True
        # The regular stop circle can miss a legal corner of the square.
        if not areas.start(pos).isdisjoint(areas.near(point, limit + radius, half_side=.5)):
            return True
    return False


def wall_access_reason(rows, rules, own, point, *, gates=("gate",), actor=None, types=None,
                       placing=False):
    """Return a known obstruction, or "" if this seat cannot rule out access.

    Only a new placement can seal a previously reachable unfinished wall.
    The actor filter applies to the proposed job, never to the existing crew.
    Both Unit and the seat's Own represent the same local footprints.
    """
    types = rules.types if types is None else types
    rows, point = tuple(rows), tuple(point)
    site = Grid.footprint(point, (1, 1))
    closed, workers, pending = set(), [], []
    for u in own:
        spec = types[u.kind]
        if spec.footprint:
            if u.kind not in rules.supplies and u.kind not in gates:
                closed.update(Grid.footprint(u.pos, spec.dimensions))
                if (placing and one_cell_wall(spec, rules)
                        and (getattr(u, "builders_needed", 0) or not getattr(u, "finished", True))):
                    pending.append(tuple(u.pos))
        elif not u.inside and spec.medium == "land" and spec.gathers:
            workers.append((u.id, u.pos, spec.radius))

    after = regions(rows, frozenset(closed.union(site)), "land")
    limit = wall_work_limit(rows)
    if not _can_work(after, workers, point, limit, actor):
        return "wall_unreachable"
    if pending:
        before = regions(rows, frozenset(closed), "land")
        # Do not turn an unrelated, already inaccessible site into a veto.
        for prior in pending:
            if not _can_work(after, workers, prior, limit) and _can_work(before, workers, prior, limit):
                return "wall_blocks_site"
    return ""


def wall_accessible(rows, rules, own, point, *, gates=("gate",), actor=None, types=None):
    """Can any field worker approach a proposed one-cell wall or work now?

    Use public terrain and own fixed footprints only. Ignore gates, trees,
    mobile occupants and all foreign structures. A positive result cannot
    guarantee a path. A menu may pass view.own and an actor to test one
    assignment. For placement also check wall_access_reason(..., placing=True).
    """
    return not wall_access_reason(rows, rules, own, point, gates=gates, actor=actor, types=types)


class Ways:
    """The best way that is known from a place to a site: ``(suspects, steps)``.

    ``suspects`` are the possible obstacles that it has to cross, as few as there can be. Unlike a
    path, the pair does not depend on ties. It gets smaller exactly when something on the way to
    this site has opened, and a change anywhere else leaves it alone.
    """

    def __init__(self, rows, sure, maybe, medium):
        grid = Grid(rows)
        grid.solid = dict.fromkeys(sure, 1)
        self.mask, self.width, self.height = bytes(grid.navigation_mask(medium)), grid.width, grid.height
        self.maybe, self._known = maybe, {}

    def open(self, x, y):
        return 0 <= x < self.width and 0 <= y < self.height and self.mask[y * self.width + x] == 1

    def best(self, pos, point, radius):
        """None if only certain obstacles already shut the way."""
        start = floor(pos[0]), floor(pos[1])
        key = start, point, radius
        if key not in self._known:
            self._known[key] = self._search(start, point, radius)
        return self._known[key]

    def _search(self, start, point, radius):
        px, py = point
        costs, queue = {start: (0, 0)}, [(0, 0, 0, start)]
        while queue:
            suspects, _, steps, (x, y) = heappop(queue)
            if costs[x, y] < (suspects, steps):
                continue
            if _gap(x, y, point) <= radius:
                return suspects, steps
            for dx, dy in CARDINAL:
                cell = i, j = x + dx, y + dy
                if not self.open(i, j):
                    continue
                cost = suspects + (cell in self.maybe), steps + 1
                if cell not in costs or cost < costs[cell]:
                    costs[cell] = cost
                    ahead = max(0., abs(i + .5 - px) + abs(j + .5 - py) - 2 * radius - 2)
                    heappush(queue, (cost[0], cost[1] + ahead, cost[1], cell))
        return None


@lru_cache(maxsize=16)
def ways(rows, sure, maybe, medium):
    return Ways(rows, sure, maybe, medium)


def _opened(old, new):
    """Whether the way got better since. With suspects left, only one fewer of them counts."""
    return bool(old and new) and (new[0] < old[0] or old[0] == 0 and new < old)


@dataclass(slots=True)
class Attempts:
    """A policy's memory between observations. Plain data, so every state table can keep it."""
    # worker -> (site, x, y, tick since when it stands there without having arrived, best known way)
    still: dict = field(default_factory=dict)
    # (site, worker) -> (x, y, tick, best known way at that time): no arrival from this position
    failed: dict = field(default_factory=dict)
    # worker -> tick of its last move to another site
    moved: dict = field(default_factory=dict)
    # worker -> (tick, reason, new site): ordered to another site, not yet known to be accepted
    leaving: dict = field(default_factory=dict)
    # worker -> reason, for those left without another site by the last observation
    waiting: dict = field(default_factory=dict)
    blocking: bool = False      # a possible obstacle has proved to be a real one
    # Seen by this policy, cumulative. ``waiting`` counts worker observations.
    counts: dict = field(default_factory=lambda: dict(unreachable=0, stalled=0, reassigned=0, waiting=0))

    def copy(self):
        return Attempts(self.still.copy(), self.failed.copy(), self.moved.copy(), self.leaving.copy(),
                        {}, self.blocking, self.counts.copy())

    def settle(self, answers):
        """Count a move, and begin its cooldown, only when the World has accepted it."""
        for worker in [k for k in self.leaving if k in answers]:
            tick, why, _ = self.leaving.pop(worker)
            if answers[worker]:
                self.counts["reassigned"] += 1
                self.counts["unreachable"] += why == "unreachable"
                self.moved[worker] = tick


class Reach:
    """One observation. Works on a copy of the memory, which the policy commits afterwards."""

    def __init__(self, gov, view, types, fields):
        self.view, self.types, self.fields = view, types, fields
        self.rows = gov.grid.rows
        self.stall, self.retry, self.cooldown = (
            gov.gather_access[k] * view.hz for k in ("stall_s", "retry_s", "cooldown_s"))
        self.memory = gov.attempts.copy() if gov.attempts else Attempts()
        memory, now, alive = self.memory, view.tick, {u.id for u in view.own}
        if not gov.receipts:
            # The next View has to tell such a policy whether a move was accepted. A policy with
            # receipts never guesses: a move that nobody confirmed is not counted.
            memory.settle({u.id: u.order.verb == "gather" and u.order.target == memory.leaving[u.id][2]
                           for u in view.own if u.id in memory.leaving})
        memory.leaving = {}
        memory.failed = {k: v for k, v in memory.failed.items()
                         if k[1] in alive and now - v[2] < self.retry}
        memory.moved = {k: t for k, t in memory.moved.items()
                        if k in alive and now - t < self.cooldown}
        self._gov, self._cells, self._maps = gov, None, {}     # maps are made on demand
        if memory.failed:
            # A failure is void once the way has opened, as far as this seat knows. All others stay.
            kinds, nodes = {u.id: u.kind for u in view.own}, {n[0]: n for n in view.resources}
            for key, (x, y, _, way) in list(memory.failed.items()):
                node = nodes.get(key[0])
                if node and _opened(way, self.way(kinds[key[1]], (x, y), node)):
                    del memory.failed[key]
        self.tried = {}         # site -> [(worker, x, y)] of failures that still count
        for (site, worker), (x, y, *_) in memory.failed.items():
            self.tried.setdefault(site, []).append((worker, x, y))
        self._starts, self._reasons, self._groups = {}, {}, {}

    def _structures(self):
        """(sure, possible) obstacles among the structures this seat sees or remembers."""
        gov, view, kinds = self._gov, self.view, self._gov.rules.types
        relations = getattr(view, "relations", None)
        passing = {uid for uid, locked, _ in relations.gates if not locked} if relations else set()
        partners = getattr(view, "partners", ())
        config = (gov.book.get("systems") or {}).get("relations") or {}
        gates = {*config.get("gates", ("gate",)), *(u.kind for u in view.own if u.id in passing)}
        sure, maybe = set(), set()
        for u in (*view.own, *view.visible, *view.memory):
            spec = kinds[u.kind]
            if not spec.footprint or u.kind in gov.rules.supplies:
                continue
            owner = getattr(u, "owner", view.owner)
            if owner == view.owner:
                if u.id in passing:
                    continue
                shut = sure
            else:       # ``partners`` includes the seat itself
                shut = maybe if relations and owner in partners and u.kind in gates else sure
            shut.add((u.pos, spec.dimensions))
        return frozenset(sure), frozenset(maybe)

    def _closed(self):
        """(certain, possible) obstacles as cells."""
        if self._cells is None:
            sure, maybe = self._structures()
            self._cells = _covered(sure), _covered(maybe) | {
                (floor(x), floor(y)) for _, kind, (x, y), amount, on, _ in
                self.view.resources if kind == "wood" and amount and on == "land"}
        return self._cells

    def _map(self, which, medium):
        key = which, medium
        if key not in self._maps:
            sure, maybe = self._closed()
            self._maps[key] = regions(self.rows, sure | maybe if which else sure, medium)
        return self._maps[key]

    def way(self, kind, pos, node):
        """Evidence for a failure: the best way that this seat knows from here to a site."""
        medium = self.types[kind].medium
        if ("ways", medium) not in self._maps:
            self._maps["ways", medium] = ways(self.rows, *self._closed(), medium)
        return self._maps["ways", medium].best(pos, node[2], self.radius(node))

    def wide(self, medium):
        return self._map(0, medium)

    def narrow(self, medium):
        return self._map(1, medium)

    def radius(self, node):
        farm = self.fields.get(node[0])
        return 1 + (self.types[farm.kind].footprint / 2 if farm else 0)

    def _from(self, areas, u):
        key = id(areas), u.id       # self._maps keeps both maps alive
        if key not in self._starts:
            self._starts[key] = areas.start(u.pos)
        return self._starts[key]

    def _open(self, areas, u, node):
        """Exactly when the engine finds a route on a map with these obstacles."""
        r = self.radius(node)
        if not self._from(areas, u).isdisjoint(areas.near(node[2], r)):
            return True
        x, y = floor(u.pos[0]), floor(u.pos[1])
        return _gap(x, y, node[2]) <= r

    def certain(self, u, node):
        return self._open(self.narrow(self.types[u.kind].medium), u, node)

    def note(self, gatherers):
        """Track workers on their way out. ``gatherers`` holds (worker, node) pairs."""
        memory, now, still = self.memory, self.view.tick, {}
        for u, node in gatherers:
            gap = hypot(u.pos[0] - node[2][0], u.pos[1] - node[2][1]) - self.radius(node)
            if gap <= 1e-8:
                continue
            old = memory.still.get(u.id)
            if not old or old[:3] != (node[0], *u.pos):
                still[u.id] = (node[0], *u.pos, now, None)
                continue
            still[u.id] = old
            if self.reason(u, node):
                continue
            # Waiting for a place at a crowded site is normal, and the way there is fine.
            if gap > _QUEUE or not self.certain(u, node):
                way, since = self.way(u.kind, u.pos, node), old[3]
                if _opened(old[4], way):
                    since = now     # This is a new attempt. The old one says nothing about it.
                still[u.id] = (*old[:3], since, way)
                # Without earlier evidence nobody could tell whether the way has just opened.
                if old[4] is None or now - since < self.stall:
                    continue
                memory.failed[node[0], u.id] = (*u.pos, now, way)
                self.tried.setdefault(node[0], []).append((u.id, *u.pos))
                memory.counts["stalled"] += 1
                if not self.certain(u, node):
                    memory.blocking = True
        memory.still = still
        self._reasons.clear()       # a failure of one worker can speak for others
        self._groups.clear()

    def group(self, u):
        """Workers in one connected area share every answer until a failure is remembered."""
        if u.id not in self._groups:
            medium = self.types[u.kind].medium
            areas = self._maps.get((0, medium)) or self.wide(medium)
            area = None if self.tried else areas.at(floor(u.pos[0]), floor(u.pos[1]))
            self._groups[u.id] = u.id if area is None else (medium, area)
        return self._groups[u.id]

    def reason(self, u, node):
        """Why this worker cannot get to this site: ``unreachable``, ``stalled`` or ``""``."""
        key = self.group(u), node[0]
        if key not in self._reasons:
            self._reasons[key] = self._reason(u, node)
        return self._reasons[key]

    def _reason(self, u, node):
        medium = self.types[u.kind].medium
        if not self._open(self.wide(medium), u, node):
            return "unreachable"
        tried = self.tried.get(node[0])
        if not tried:
            return ""
        areas = self.narrow(medium)
        here, sure = self._from(areas, u), self.certain(u, node)
        for worker, x, y in tried:
            if sure:
                # No known cause, so it says nothing about any other worker or position.
                if worker == u.id and (x, y) == u.pos:
                    return "stalled"
            elif not here.isdisjoint(areas.start((x, y))):
                # Whoever can surely walk to where that worker stood is just as shut out.
                return "stalled"
        return ""

    def rank(self, u, node):
        """After the first real surprise, prefer sites whose way is certain."""
        return self.memory.blocking and not self.certain(u, node)

    def may_leave(self, u):
        return u.id not in self.memory.moved

    def leave(self, u, why, site):
        self.memory.leaving[u.id] = self.view.tick, why, site

    def wait(self, u, why):
        self.memory.counts["waiting"] += 1
        self.memory.waiting[u.id] = why

    def unloading(self, u, depots):
        """True if a finished drop-off for this load can be walked to, as far as known."""
        medium = self.types[u.kind].medium
        areas = self.narrow(medium) if self.memory.blocking else self.wide(medium)
        here = self._from(areas, u)
        for d in depots:
            spec = self.types[d.kind]
            if not d.finished or spec.medium != medium or u.cargo_kind not in spec.accepts:
                continue
            cells = Grid.footprint(d.pos, spec.dimensions) if spec.footprint else (
                (floor(d.pos[0]), floor(d.pos[1])),)
            if not here.isdisjoint(areas.around(
                    (x + dx, y + dy) for x, y in cells for dx, dy in ((0, 0), *CARDINAL))):
                return True
        return False


def held_up(w, u):
    """What stops one gatherer, from facts its own seat has: its order, load and drop-offs, and
    whether the route on that seat's known map failed. For reports and displays; it changes
    nothing, and no policy reads it.

    ``site``      no known way to the resource
    ``depot``     loaded, no known way to a drop-off
    ``no_depot``  loaded, and the seat has no finished drop-off for this load
    """
    if u.inside or u.order.verb not in ("gather", "drop"):
        return ""
    if u.cargo and (u.returning or u.order.verb == "drop"):
        medium = w.spec(u).medium
        if not any(v.owner == u.owner and not v.builders_needed and w.spec(v).medium == medium
                   and u.cargo_kind in w.spec(v).accepts for v in w.units.values()):
            return "no_depot"
        return "depot" if u.blocked else ""
    return "site" if u.blocked and u.order.verb == "gather" else ""
