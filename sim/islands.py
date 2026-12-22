"""Public island geometry and a replaceable seaborne opening for standard matches."""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import dist, floor

from .map import CARDINAL, Grid
from .model import Order
from .rules import integer, number
from .settlement import Governor

# Land offsets in the opening are base-relative. Water offsets refer to the original coastline.
DEFAULT_SHORE_DISTANCE = 5


def layout(count, spacing, settings):
    """One island per start, with connected water between and around all land masses."""
    if not isinstance(settings, dict) or set(settings) - {
        "half_width",
        "depth",
        "shore_distance",
        "north_water",
        "south_water",
        "edge_water",
    }:
        raise ValueError("unexpected island layout option")
    half = integer(settings.get("half_width", 11), 11)
    depth = integer(settings.get("depth", 18), 15)
    distance = integer(settings.get("shore_distance", DEFAULT_SHORE_DISTANCE), 3)
    if depth - distance < 8:
        raise ValueError("not enough land behind the starting base")
    north = integer(settings.get("north_water", 2), 1)
    south = integer(settings.get("south_water", 16), 7)
    edge = integer(settings.get("edge_water", 5), 1)
    if spacing <= 2 * half:
        raise ValueError("island width must leave a water channel")
    width = 2 * (half + edge) + (count - 1) * spacing
    points = [(edge + half + i * spacing, north + depth - distance) for i in range(count)]
    row = ["~"] * width
    for x, _ in points:
        row[x - half : x + half] = ["."] * (2 * half)
    sea = "~" * width
    return Grid([sea] * north + ["".join(row)] * depth + [sea] * south), points


def component(grid, point):
    """A public, immutable land component. Never query the live occupancy layer."""
    if not grid.contains(point) or grid.rows[floor(point[1])][floor(point[0])] != ".":
        raise ValueError("a land component must start on land")
    # Even the home center may be occupied by a town center. Only the immutable
    # substrate determines whether travelling between two islands needs a ship.
    cells = {tuple(map(floor, point))}
    frontier = list(cells)
    while frontier:
        x, y = frontier.pop()
        for i, j in CARDINAL:
            cell = x + i, y + j
            cx, cy = cell
            if (
                cell not in cells
                and 0 <= cx < grid.width
                and 0 <= cy < grid.height
                and grid.rows[cy][cx] == "."
            ):
                cells.add(cell)
                frontier.append(cell)
    return frozenset(cells)


@dataclass
class Voyage:
    boat: int
    began: int
    port: tuple | None = None
    manifest: tuple = ()
    destination: tuple | None = None
    landing: tuple | None = None
    last_load: int = 0
    retry: int = 0
    attempted: bool = False
    best: float = float("inf")


class IslandGovernor(Governor):
    """Share the normal economy. An expedition may use only one owner's assets and contacts."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        crossing = self.book.get("crossing", {})
        if not isinstance(crossing, dict) or set(crossing) - {
            "enabled",
            "carrier",
            "party",
            "wait_s",
            "min_age",
            "escort",
        }:
            raise ValueError("unexpected crossing option")
        self.enabled = crossing.get("enabled", True)
        if type(self.enabled) is not bool:
            raise ValueError("expected a boolean ferry switch")
        self.ferry = crossing.get("carrier", "transport")
        if self.enabled:
            vessel = self.rules.types.get(self.ferry) if isinstance(self.ferry, str) else None
            if (
                not vessel
                or vessel.producer != self.book["port"]
                or not vessel.transport
                or vessel.medium != "water"
                or not vessel.speed
            ):
                raise ValueError("the island opening needs a mobile transport produced at the port")
            self.party = integer(crossing.get("party", min(vessel.transport, 3)), 1)
            if self.party > vessel.transport:
                raise ValueError("embarkation threshold exceeds capacity")
            self.wait_s = number(crossing.get("wait_s", 36), 0.01)
            self.min_age = integer(crossing.get("min_age", 2), 1)
            self.escort = integer(crossing.get("escort", 1))
        self.islands = {p: component(self.grid, p) for p in (self.home, *self.opponents)}
        self.shore = max(y for x, y in self.islands[self.home]) + 1
        self.voyage = None
        self.trips = 0

    def __call__(self, view):
        # Resource handles remain unchanged, even for a sparse visible subset.
        home = self.islands[self.home]
        local = replace(
            view,
            resources=tuple(
                r for r in view.resources if r[4] == "water" or tuple(map(floor, r[2])) in home
            ),
        )
        usual = super().__call__(local)
        return Crossing(self, view, usual).orders()


class Crossing:
    """Build a legal joint order list, preserving the normal controller's paid commitments."""

    def __init__(self, gov, view, orders):
        self.gov, self.view = gov, view
        self.types = gov.rules.types
        self.orders_by_actor = {o.actor: o for o in orders}
        self.own = {u.id: u for u in view.own}
        self.land = [u for u in view.own if not u.inside and self.army(u, "land")]
        self.hostiles = [u for u in view.visible if u.owner not in view.allies]
        self.ports = [u for u in view.own if u.finished and u.kind == gov.book["port"]]
        self.producers = {s.producer for s in self.types.values() if s.producer}

    def army(self, u, medium):
        s = self.types[u.kind]
        return s.medium == medium and not s.gathers and s.speed and s.attack

    def issue(self, u, verb, target=0, point=None, item=""):
        order = Order(u.id, verb, target, point, item)
        self.orders_by_actor.pop(u.id, None)
        if order != u.order:
            self.orders_by_actor[u.id] = order

    def on(self, u, island):
        return tuple(map(floor, u.pos)) in self.gov.islands[island]

    def train(self, available):
        g = self.gov
        vessel = self.types[g.ferry]
        if (
            len(available) < g.party
            or self.view.age < max(g.min_age, vessel.age)
            or sum(bool(self.army(u, "water")) for u in self.view.own) < g.escort
            or any(g.ferry in u.queue for u in self.ports)
        ):
            return
        known = set(self.view.techs) | {u.kind for u in self.view.own if u.finished}
        if not set(vessel.requires) <= known:
            return
        port = next((u for u in self.ports if not u.queue), None)
        if not port:
            return
        pending = self.orders_by_actor.get(port.id)
        if pending and (pending.verb != "train" or pending.item == g.book["fisher"]):
            return
        spend = list(vessel.cost)
        needed = (
            self.view.pop
            + vessel.pop
            + sum(self.types[k].pop for u in self.view.own for k in u.queue if k in self.types)
        )
        for actor, order in self.orders_by_actor.items():
            if actor == port.id or order.verb not in ("build", "train", "research", "renew"):
                continue
            if order.verb == "research":
                item = g.rules.techs[order.item]
            elif order.verb == "renew":
                item = self.types[g.book["field"]]
            else:
                item = self.types[order.item]
            if order.verb == "train":
                needed += item.pop
            spend = [v + c for v, c in zip(spend, item.cost)]
        if needed <= self.view.limit and all(n <= v for n, v in zip(spend, self.view.stock)):
            self.issue(port, "train", item=g.ferry)

    def beach(self, island, attempt, away, current=None):
        """Choose two adjacent cells, one wet and one dry, from known terrain and structures."""
        g = self.gov
        blocked = set()
        for u in (*self.view.own, *self.view.visible, *self.view.memory):
            s = self.types[u.kind]
            if s.footprint and u.kind != g.book["field"]:
                blocked.update(g.grid.footprint(u.pos, s.dimensions))
        if away:
            # A known empty dry tile directly adjacent to the ship is enough for at
            # least one passenger. Recheck occupied tiles after a partial landing.
            for u in (*self.view.visible, *self.view.own):
                s = self.types[u.kind]
                if not s.footprint and s.medium == "land" and not getattr(u, "inside", 0):
                    blocked.add(tuple(map(floor, u.pos)))
        options = []
        for x, y in g.islands[island]:
            if y != g.shore - 1 or (x, y) in blocked or (x, y + 1) in blocked:
                continue
            if not g.grid.open(x, y + 1, "water"):
                continue
            d = (x + 0.5 - island[0]) * g.facing
            rank = (abs(abs(d) - 8), d < 0) if away else (abs(d - 4), d < 0)
            options.append((rank, d, (x + 0.5, y + 0.5)))
        if not options:
            return None
        if current is not None and any(point == current for _, _, point in options):
            return current
        return sorted(options)[attempt % len(options)][2]

    def board(self, boat, waiting):
        g = self.gov
        v = g.voyage
        tick = self.view.tick
        occupied = boat.capacity_used
        period = max(1, round(g.wait_s * self.view.hz))
        if v.last_load != occupied:
            v.last_load = occupied
            v.began = tick
        if occupied >= g.party or (occupied and tick - v.began >= period):
            v.destination = g.opponents[g.trips % len(g.opponents)]
            v.began = tick
            v.landing = None
            v.retry = 0
            return
        elapsed = tick - v.began
        if v.port is None or elapsed >= period:
            v.retry += int(elapsed >= period)
            v.port = self.beach(g.home, v.retry, False)
            if elapsed >= period:
                # A busy or blocked quay must not attract an endless stream of orders.
                v.began = tick
                v.manifest = ()
        if v.port is None:
            self.issue(boat, "guard")
            return
        wet = v.port[0], v.port[1] + 1
        if dist(boat.pos, wet) > 0.15:
            self.issue(boat, "move", point=wet)
        else:
            self.issue(boat, "guard")
        # Hold a small group at a known accessible beach. Do not send the whole army.
        if not v.manifest:
            ranked = sorted(
                waiting, key=lambda u: (self.types[u.kind].group != "siege", dist(u.pos, v.port), u.id)
            )
            v.manifest = tuple(u.id for u in ranked[: g.party - occupied])
        for soldier in waiting:
            if soldier.id not in v.manifest:
                continue
            if (
                dist(boat.pos, wet) <= 0.15
                and dist(soldier.pos, v.port) < 0.9
                and floor(soldier.pos[1]) == floor(v.port[1])
            ):
                self.issue(soldier, "board", boat.id)
            else:
                self.issue(soldier, "move", point=v.port)

    def deliver(self, boat):
        g = self.gov
        v = g.voyage
        tick = self.view.tick
        if not boat.capacity_used:
            g.trips += 1
            g.voyage = Voyage(boat.id, tick)
            return
        # Compare only what this seat knows. A newly visible building can
        # invalidate the original beach before the first unload is attempted.
        patience = max(1, round(g.wait_s * self.view.hz))
        stalled = tick - v.began > patience
        if (v.attempted and v.last_load == boat.capacity_used) or stalled:
            v.landing = None
            v.retry += 1
        v.attempted = False
        v.last_load = boat.capacity_used
        site = self.beach(v.destination, v.retry, True, v.landing)
        if site != v.landing:
            v.best = float("inf")
            v.began = tick
        v.landing = site
        if v.landing is None:
            self.issue(boat, "guard")
            return
        wet = v.landing[0], v.landing[1] + 1
        remaining = dist(boat.pos, wet)
        if remaining < v.best - 0.25:
            v.best, v.began = remaining, tick
        if remaining > 0.48:
            self.issue(boat, "move", point=wet)
        else:
            v.attempted = True
            self.issue(boat, "unload", point=v.landing)

    def fight(self, u, island):
        """Never chase unreachable enemy soldiers on another island."""
        g = self.gov
        spec = self.types[u.kind]

        def rank(t):
            foe = self.types[t.kind]
            if spec.group == "siege":
                return (
                    not foe.footprint,
                    t.kind not in self.producers,
                    t.kind != g.book["base"],
                    dist(t.pos, u.pos),
                )
            return (bool(foe.footprint), t.kind not in self.producers, dist(t.pos, u.pos), t.hp)

        enemies = [v for v in self.hostiles if self.on(v, island)]
        if enemies:
            self.issue(u, "attack", min(enemies, key=rank).id)
        elif island == g.home:
            self.issue(u, "guard")
        else:
            seen = [
                v for v in self.view.memory if v.owner not in self.view.allies and self.on(v, island)
            ]
            if seen:
                point = min(seen, key=rank).pos
            else:
                sweep = [(0, 0), (-6, -7), (6, -7), (5, 2), (-5, 2)]
                idx = int(self.view.tick / (g.book["tactics"]["search_s"] * self.view.hz)) % len(sweep)
                dx, dy = sweep[idx]
                point = island[0] + g.facing * dx, island[1] + dy
            self.issue(u, "assault", point=point)

    def orders(self):
        g = self.gov
        waiting = []
        for unit in self.land:
            island = next((p for p in g.islands if self.on(unit, p)), None)
            if island is None:
                self.issue(unit, "guard")
                continue
            self.fight(unit, island)
            if island == g.home:
                waiting.append(unit)
        if not g.enabled:
            return tuple(self.orders_by_actor.values())
        boat = next((u for u in self.view.own if u.kind == g.ferry and not u.inside), None)
        if not boat:
            g.voyage = None
            self.train(waiting)
        else:
            if not g.voyage or g.voyage.boat != boat.id:
                g.voyage = Voyage(boat.id, self.view.tick)
            if not g.voyage.destination:
                self.board(boat, waiting)
            if g.voyage.destination:
                self.deliver(boat)
        return tuple(self.orders_by_actor.values())
