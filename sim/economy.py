"""Shared resource, construction and production clocks.

Stocks/cargo are integer resources. Work is fixed-point and unusable until a
worker completes the return trip. Interruptions preserve delivered inventory.
"""
from __future__ import annotations

from math import floor, hypot

from .combat import contact_goal, separation, travel
from .dropoff import adjacent_berths, path_length, select_dropoff
from .model import Job, Order
from .reach import one_cell_wall, wall_access_reason, wall_work_limit
from .rules import RESOURCES, prerequisites, producers, research_kernel

try:
    from .native import economy as kernels
    accelerator = kernels.current
except ImportError as exc:
    # A reduced Python-only distribution may omit the optional package.
    if exc.name != __package__ + ".native":
        raise
    kernels = None

    def accelerator():
        return None


def _pay(p, price):
    if (api := accelerator()) is not None:
        paid = api.post(p, kernels.PAY, "spent", price)
        if paid is not None:
            return paid
    if any(v < q for v, q in zip(p.stock, price)):
        return False
    for i, q in enumerate(price):
        p.stock[i] -= q
    p.log_cost("spent", price)
    return True


def _credit(p, amount, reason):
    if (api := accelerator()) is not None and api.post(p, kernels.CREDIT, reason, amount):
        return
    for i, v in enumerate(amount):
        p.stock[i] += v
    p.log_cost(reason, amount)


def _record(p, reason, amount):
    """Book goods that never reach the stock."""
    if (api := accelerator()) is None or not api.post(p, kernels.RECORD, reason, amount):
        p.log_cost(reason, amount)


def _bundle(resource, amount):
    return tuple(amount if r == resource else 0 for r in RESOURCES)


def _system(w, name):
    """An attached module from ``World(systems=...)``, else None (original engine)."""
    systems = getattr(w, "systems", None)
    return getattr(systems, name, None) if systems is not None else None


def _tracked(w, node):
    """The harvest system when it models ``node``; unregistered nodes keep the old rules."""
    harvest = _system(w, "harvest")
    return harvest if harvest is not None and harvest.source(node.id) is not None else None


def unlocked(w, p, item):
    if item.age > p.age or item.name in p.disabled or item.name in p.aliases:
        return False
    if not (item.requires or item.requires_any):
        return True
    complete = {u.kind for u in w.units.values() if u.owner == p.slot.id and not u.builders_needed}
    return prerequisites(item, complete | set(p.techs), p.aliases)


def upgraded(w, p, name):
    return p.aliases.get(name, name)


# The four helpers below apply a command that already passed every check and payment.
# World.issue and the optional native command executor share them.
def _enqueue(w, p, u, name, item, pop):
    p.reserved += pop
    u.queue.append(Job(name, max(1, w.ticks(item.seconds)), item.cost, pop))
    w.event("queued", u.id, item=name, cost=item.cost)


def _cancel_head(w, p, u):
    job = u.queue.pop(0)
    p.reserved -= job.pop
    _credit(p, job.spent, "refund")
    w.event("cancelled", u.id, item=job.item, refund=job.spent)


def _place_foundation(w, u, order, item, fort=None):
    uid = w.spawn(u.owner, order.item, order.point, hp=1, foundation=True)
    if fort:
        fort.record(w.units[uid])
    construction = _system(w, "construction")
    if construction is not None:
        construction.register(w, w.units[uid], item.cost)
    u.assign(Order(u.id, "finish", uid))
    w.event("foundation", uid, builder=u.id, cost=item.cost)


def _start_renewal(w, u, field, item):
    field.builders_needed = max(1, w.ticks(item.seconds))
    field.renewing = True
    construction = _system(w, "construction")
    if construction is not None:
        construction.register(w, field, item.cost)
    u.assign(Order(u.id, "finish", field.id))
    w._dirty = True
    w.event("reseeding", field.id, owner=u.owner, builder=u.id, cost=item.cost)


def _queue(w, p, u, order):
    kernel = research_kernel() if order.verb == "research" else None
    if kernel is not None and (reason := kernel.admit(w, p, u, order.item)) is not None:
        return reason or _purchase(w, p, u, order.item, p.definitions[order.item], 0)
    if u.builders_needed or len(u.queue) >= 5:
        return "queue_unavailable"
    name = order.item
    if order.verb == "research":
        item = p.definitions.get(name)
        if not item or (item.new_age and item.age != p.age):
            return "unknown_or_outdated_tech"
        if name in p.techs or any(u2.owner == u.owner and any(j.item == name for j in u2.queue)
                                for u2 in w.units.values()):
            return "duplicate_tech"
        pop = 0
    else:
        item = p.types.get(name)
        if not item or item.footprint or upgraded(w, p, name) != name:
            return "unknown_or_outdated_unit"
        pop = item.pop
    if u.kind not in producers(item, p.aliases) or not unlocked(w, p, item):
        return "locked"
    if pop and p.pop + p.reserved + pop > p.limit:
        return "population"
    return _purchase(w, p, u, name, item, pop)


def _purchase(w, p, u, name, item, pop):
    if not _pay(p, item.cost):
        return "resources"
    _enqueue(w, p, u, name, item, pop)
    return ""


def _water_supply(w, item):
    return bool(item.footprint) and item.medium == "water" and item.name in w.rules.supplies


def _can_build(w, u, item, site=None):
    worker = w.spec(u)
    if u.builders_needed or worker.footprint or not item.footprint or not worker.gathers:
        return False
    if _water_supply(w, item):
        if worker.medium != "water" or w.rules.supplies[item.name][0] not in worker.gathers:
            return False
        harvest = _system(w, "harvest")
        if harvest is not None:
            node = w.nodes.get(site.resource_id) if site is not None and site.resource_id else None
            if node is not None and harvest.source(node.id) is not None:
                return harvest.allowed(w, u, node)
            source = harvest.farm_sources.get(item.name)
            if source is not None:
                gatherers = harvest.sources[source].gatherers
                if gatherers is not None and u.kind not in gatherers:
                    return False
        return True
    return worker.medium == "land"


def _wall_access_error(w, u, item, point, *, placing=False):
    if not (w.construction and w.construction.require_wall_access and one_cell_wall(item, w.rules)):
        return ""
    relations = w.systems.relations
    gates = relations.gates if relations else ()
    own = (v for v in w.units.values() if v.owner == u.owner)
    return wall_access_reason(w.grid.rows, w.rules, own, point, gates=gates, placing=placing,
                              types=w.players[u.owner].types)


def _foundation(w, p, u, order):
    from .map import CARDINAL

    item = p.types.get(order.item)
    if (not item or not item.footprint or not unlocked(w, p, item)
            or not w.grid.contains(order.point) or not _can_build(w, u, item)):
        return "locked"
    if hypot(u.x - order.point[0], u.y - order.point[1]) > w.spec(u).sight:
        return "unseen_site"
    try:
        cells = set(w.grid.footprint(order.point, item.dimensions))
    except ValueError:
        return "bad_alignment"
    # Report only a failure the issuing seat can establish on its own.
    # Test before consulting physical occupancy or spending any resources.
    if reason := _wall_access_error(w, u, item, order.point, placing=True):
        return reason
    fort = _system(w, "fortifications")
    segments = fort.replacement(w, u.owner, item, cells) if fort else ()
    # Existing, paid wall cells have already passed the terrain test.
    if (not segments and not all(w.grid.buildable(x, y, item.medium) for x, y in cells)
            or any(not other.inside and (floor(other.x), floor(other.y)) in cells
                   and other not in segments for other in w.units.values())
            or any(n.amount and (floor(n.pos[0]), floor(n.pos[1])) in cells for n in w.nodes.values())):
        return "occupied"
    if item.medium == "water" and not _water_supply(w, item) and not any(
            w.grid.open(x+dx, y+dy, "land") for x, y in cells for dx, dy in CARDINAL):
        return "no_shore"
    if not _pay(p, item.cost):
        return "resources"
    if segments:
        fort.replace(w, segments)
    _place_foundation(w, u, order, item, fort)
    return ""


def _assigned(w, worker, target):
    return any(v.owner == worker.owner and v.id != worker.id and v.order.verb == "gather"
               and v.order.target == target for v in w.units.values())


def _assign_gather(u, order, *, reset=False):
    if u.order != order:
        u.assign(order)
        if reset or u.mine != order.target:
            u.work = 0
            u.mine = order.target
    elif reset:
        u.work = 0
        u.mine = order.target


def _renew(w, p, u, order):
    field = w.units.get(order.target)
    if (not field or field.owner != u.owner or field.builders_needed or not field.resource_id
            or field.kind not in w.rules.supplies):
        return "not_spent_site"
    node = w.nodes[field.resource_id]
    item = w.spec(field)
    if (node.amount or not _can_build(w, u, item, field)
            or node.kind not in w.spec(u).gathers or item.medium != w.spec(u).medium):
        return "not_spent_site"
    if _assigned(w, u, node.id):
        return "field_busy"
    if not unlocked(w,p,item):
        return "locked"
    if not _pay(p, item.cost):
        return "resources"
    _start_renewal(w, u, field, item)
    return ""


def command(w, u, order):
    p = w.players[u.owner]
    if order.verb in ("research", "train"):
        return _queue(w, p, u, order)
    if order.verb == "cancel":
        if not u.queue:
            return "empty"
        _cancel_head(w, p, u)
        return ""
    if order.verb == "build":
        return _foundation(w, p, u, order)
    if order.verb == "renew":
        return _renew(w,p,u,order)
    if order.verb == "drop":
        if order.target or order.item or order.point is not None:
            return "invalid_drop"
        if not u.cargo or not w.spec(u).gathers:
            return "empty_load"
        if not any(v.owner == u.owner and not v.builders_needed and
                   w.spec(v).medium == w.spec(u).medium and u.cargo_kind in w.spec(v).accepts
                   for v in w.units.values()):
            return "no_depot"
        # Keep the current harvest assignment and accrued fractional work. A
        # repeated request during the trip must not restart movement.
        if u.order.verb not in ("gather", "drop"):
            u.assign(order)
        if not u.returning:
            u.path.clear()
            u.path_goal = ()
            u.returning = True
        return ""
    if order.verb == "gather":
        n = p.resources.get(order.target)
        harvest = _tracked(w, w.nodes[order.target]) if n else None
        if harvest is not None:
            # Source rules decide who may gather. They read the node's fixed kind, medium and
            # source, never its live amount, so the referee's unseen stock leaks nothing.
            if not harvest.allowed(w, u, w.nodes[order.target]):
                return "unknown_resource"
        elif not n or n[1] not in w.spec(u).gathers or n[4] != w.spec(u).medium:
            return "unknown_resource"
        if w.nodes[order.target].farm:
            if not n[3]:
                return "spent_site"
            if _assigned(w,u,order.target):
                return "field_busy"
        _assign_gather(u, order)
        return ""
    if order.verb == "unload":
        return _unload(w, u, order.point, passenger_id=order.target)
    other = w.units.get(order.target)
    if not other or other.owner != u.owner or u.id == other.id:
        return "unavailable"
    if order.verb == "board":
        host = w.spec(other)
        if (other.builders_needed or not _can_board(w.spec(u), host)
                or other.capacity_used >= (host.transport or host.garrison)):
            return "cannot_board"
        shelter = _system(w, "shelter")
        if shelter:
            shelter.remember(w, u, other)
    elif not other.builders_needed or not _can_build(w, u, w.spec(other), other):
        return "not_building"
    elif reason := _wall_access_error(w, u, w.spec(other), other.pos):
        return reason
    u.assign(order)
    return ""


def _can_board(spec, host):
    if spec.footprint:
        return False
    if host.transport:
        return spec.medium == "land"
    return host.garrison and spec.medium == host.medium


def _occupied(w):
    # Grid.open already rejects solid footprints. A walkable footprint has
    # no single occupied center cell, especially when its width is even.
    return {(floor(v.x), floor(v.y)) for v in w.units.values()
            if not v.inside and not w.spec(v).footprint}


def _beach(w, ship, grid=None):
    """Landfall must begin on open land next to reachable shallow water."""
    from .map import CARDINAL

    grid = w.grid if grid is None else grid
    edge = set()
    for point in grid.around(ship.pos, 1.6, "water"):
        if not grid.straight(ship.pos, point, "water"):
            continue
        x, y = floor(point[0]), floor(point[1])
        for dx, dy in CARDINAL:
            if grid.open(x+dx, y+dy, "land"):
                edge.add((x+dx, y+dy))
    return edge


def _beach_goal(cell, host_pos, max_dist):
    """Interior point in ``cell`` within ``max_dist`` of ``host_pos``, else None."""
    cx, cy = cell
    limit = round(max_dist, 9)
    center = (cx + 0.5, cy + 0.5)
    if round(hypot(center[0] - host_pos[0], center[1] - host_pos[1]), 9) <= limit:
        return center
    eps = 1 / 1024
    px = min(cx + 1.0 - eps, max(cx + eps, host_pos[0]))
    py = min(cy + 1.0 - eps, max(cy + eps, host_pos[1]))
    if round(hypot(px - host_pos[0], py - host_pos[1]), 9) <= limit:
        return (px, py)
    return None


def _trim_beach_path(start, path, goals, host_pos, max_dist, routes):
    limit = round(max_dist, 9)
    for idx, pt in enumerate(path):
        if (
            (floor(pt[0]), floor(pt[1])) in goals
            and round(hypot(pt[0] - host_pos[0], pt[1] - host_pos[1]), 9) <= limit
        ):
            trimmed = path[: idx + 1]
            goal = trimmed[-1]
            if routes.straight(start, goal, "land"):
                return [goal], goal
            return trimmed, goal
    goal = path[-1]
    if routes.straight(start, goal, "land"):
        return [goal], goal
    return path, goal


def _beach_groups(goals):
    from .map import CARDINAL

    seen = set()
    groups = []
    for cell in goals:
        if cell in seen:
            continue
        seen.add(cell)
        stack = [cell]
        group = []
        while stack:
            cx, cy = stack.pop()
            group.append((cx, cy))
            for dx, dy in CARDINAL:
                nxt = (cx + dx, cy + dy)
                if nxt in goals and nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        groups.append(group)
    return groups


def _visible_crowd(w, u, goals):
    """Count visible non-footprint units occupying candidate shore cells."""
    p = w.players[u.owner]
    counts = {}
    for v in w.units.values():
        if v.id == u.id or v.inside:
            continue
        if v.owner != u.owner and v.id not in p.visible:
            continue
        if w.spec(v).footprint:
            continue
        cell = (floor(v.x), floor(v.y))
        if cell in goals:
            counts[cell] = counts.get(cell, 0) + 1
    return counts


def _board_transport(w, u, host, moves):
    spec = w.spec(u)
    target = w.spec(host)
    if host.capacity_used >= target.transport:
        w.event("full", u.id, carrier=host.id)
        u.assign(Order(u.id, "idle"))
        return
    physical = w.travel_grid(u.owner)
    if separation(u, host, spec, target) <= .9 and (floor(u.x), floor(u.y)) in _beach(w, host, physical):
        host.capacity_used += 1
        u.inside = host.id
        w.event("boarded", u.id, carrier=host.id)
        u.assign(Order(u.id, "idle"))
        return

    routes = w.routes[u.owner]
    facing = w.players[u.owner].slot.facing or 1
    max_dist = .9 + spec.radius + target.radius - 1e-6
    limit = round(max_dist, 9)
    goals = {}
    for cell in _beach(w, host, routes):
        pt = _beach_goal(cell, host.pos, max_dist)
        if pt is not None:
            goals[cell] = pt
    if not goals:
        w.event("blocked", u.id, pos=u.pos, destination=host.pos)
        u.assign(Order(u.id, "idle"))
        return

    crowd = _visible_crowd(w, u, goals)
    min_crowd = min(crowd.get(cell, 0) for cell in goals)
    ordered = sorted(
        goals.items(),
        key=lambda item: (round(hypot(u.x - item[1][0], u.y - item[1][1]), 9), item[1][0] * facing, item[1][1]),
    )
    nearest_cell, nearest_pt = ordered[0]
    if crowd.get(nearest_cell, 0) == min_crowd and routes.straight(u.pos, nearest_pt, "land"):
        travel(w, u, nearest_pt, 0., moves)
        return

    version = w.route_version(u.owner)
    if u.path and len(u.path_goal) == 4 and u.path_goal[2] == 0. and u.path_goal[3] == version:
        gx, gy = u.path_goal[0], u.path_goal[1]
        gcell = (floor(gx), floor(gy))
        if gcell in goals and round(hypot(gx - host.x, gy - host.y), 9) <= limit:
            cg = crowd.get(gcell, 0)
            if not cg or not any(
                crowd.get(c, 0) < cg
                for group in _beach_groups(goals)
                if gcell in group
                for c in group
            ):
                travel(w, u, (gx, gy), 0., moves)
                return

    best = None
    best_cost = float("inf")
    direct_cells = set()
    for cell, pt in ordered:
        dist = hypot(u.x - pt[0], u.y - pt[1])
        if dist >= best_cost + 1e-9:
            break
        if routes.straight(u.pos, pt, "land"):
            direct_cells.add(cell)
            score = dist + 2.0 * crowd.get(cell, 0)
            rank = (round(score, 9), pt[0] * facing, pt[1])
            if best is None or rank < best[0]:
                best = (rank, pt, [pt])
                best_cost = score

    groups = []
    for group in _beach_groups(goals):
        ranked = sorted(
            (round(hypot(u.x - goals[c][0], u.y - goals[c][1]), 9), goals[c][0] * facing, goals[c][1], c)
            for c in group
        )
        groups.append(ranked)
    groups.sort(key=lambda item: item[0][:3])

    for ranked in groups:
        if ranked[0][0] >= best_cost + 1e-9:
            continue
        for dist_r, _, _, cell in ranked:
            if cell in direct_cells or dist_r >= best_cost + 1e-9:
                continue
            path = routes.route(u.pos, goals[cell], "land", 0., facing)
            if not path:
                break
            trimmed, goal = _trim_beach_path(u.pos, path, goals, host.pos, max_dist, routes)
            gcell = (floor(goal[0]), floor(goal[1]))
            score = path_length(u.pos, trimmed) + 2.0 * crowd.get(gcell, 0)
            rank = (round(score, 9), goal[0] * facing, goal[1])
            if best is None or rank < best[0]:
                best = (rank, goal, trimmed)
                best_cost = score

    if best is None:
        w.event("blocked", u.id, pos=u.pos, destination=host.pos)
        u.assign(Order(u.id, "idle"))
        return

    _, goal, precomputed = best
    u.path = list(precomputed)
    u.path_goal = (goal[0], goal[1], 0., version)
    u.blocked = 0
    travel(w, u, goal, 0., moves)


def _unload(w, u, dest, *, passenger_id=0):
    spec = w.spec(u)
    shelter = _system(w, "shelter")
    if not spec.transport and not spec.garrison and not (shelter and shelter.capacity(spec)):
        return "not_a_carrier"
    if passenger_id:
        chosen = w.units.get(passenger_id)
        if not chosen or chosen.owner != u.owner or chosen.inside != u.id:
            return "passenger_unavailable"
    shore = dest or u.pos
    if not w.grid.contains(shore) or hypot(u.x-shore[0], u.y-shore[1]) > 2:
        return "too_far"
    count = 0
    taken = _occupied(w)
    beach = _beach(w, u) if spec.transport else None
    berths = (
        adjacent_berths(w.grid, u, spec, "water", include_footprint=u.id not in w.units)
        if not spec.transport and spec.medium == "water" and spec.footprint
        else None
    )
    for passenger in w.units.values():
        if passenger.inside != u.id or (passenger_id and passenger.id != passenger_id):
            continue
        cells = w.grid.around(shore, 1.75+spec.footprint/2, w.spec(passenger).medium, taken, w.players[u.owner].slot.facing or 1)
        if beach is not None:
            # Prefer the shoreline, then a short contiguous step inland. A
            # full wall, even one tile thick, cannot be vaulted by unloading.
            candidates = {(floor(x),floor(y)) for x,y in w.grid.around(shore, 1.75, "land")}
            reachable = candidates & beach
            frontier = list(reachable)
            from .map import CARDINAL
            while frontier:
                x,y = frontier.pop()
                for dx,dy in CARDINAL:
                    cell = x+dx, y+dy
                    if cell in candidates and cell not in reachable:
                        reachable.add(cell)
                        frontier.append(cell)
            cells = [p for p in cells if (floor(p[0]),floor(p[1])) in reachable]
        elif berths is not None and w.spec(passenger).medium == "water":
            cells = [p for p in cells if (floor(p[0]), floor(p[1])) in berths]
        if cells:
            passenger.x, passenger.y = cells[0]
            passenger.inside = 0
            taken.add((floor(passenger.x), floor(passenger.y)))
            u.capacity_used -= 1
            if shelter:
                shelter.left(w, u, passenger)
            count += 1
            w.event("unloaded", passenger.id, carrier=u.id, pos=passenger.pos)
    w._dirty = True
    return "" if count else "no_landing"


def _deliver(w, u, moves):
    medium = w.spec(u).medium
    drops = [v for v in w.units.values() if v.owner == u.owner and not v.builders_needed
             and w.spec(v).medium == medium and u.cargo_kind in w.spec(v).accepts]
    depot = select_dropoff(w, u, drops, moves) if drops else None
    if depot is None:
        return False
    _credit(w.players[u.owner], _bundle(u.cargo_kind, u.cargo), "delivered")
    w.event("delivery", u.id, target=depot.id, resource=u.cargo_kind, amount=u.cargo)
    u.cargo, u.cargo_kind, u.returning = 0, "", False
    u.path.clear()
    return True


def _collect(w, u, moves):
    n = w.nodes[u.order.target]
    s = w.spec(u)
    harvest = _tracked(w, n)
    capacity = s.capacity if harvest is None else harvest.capacity(u, n, s.capacity, w=w)
    exhausted = not w.players[u.owner].resources[n.id][3]
    if exhausted and not u.cargo:
        u.assign(Order(u.id, "idle"))
        w.event("depleted", u.id, target=n.id)
        return
    if u.cargo and (u.returning or u.cargo >= capacity or n.kind != u.cargo_kind or exhausted):
        u.returning = True
        if _deliver(w, u, moves) and exhausted:
            u.assign(Order(u.id, "idle"))
            w.event("depleted", u.id, target=n.id)
        return
    radius = 1 + (w.spec(w.units[n.farm]).footprint/2 if n.farm in w.units else 0)
    livestock = w.livestock
    goal = w.players[u.owner].resources[n.id][2] if livestock and n.id in livestock.animals else n.pos
    if hypot(u.x-goal[0], u.y-goal[1]) > radius + 1e-8:
        travel(w, u, goal, radius, moves)
        return
    if not n.amount:
        if u.cargo:
            # Another worker may have taken the last unit this very tick.
            # Preserve the unfinished trip until the remaining cargo is deposited.
            u.returning = True
            return
        u.assign(Order(u.id, "idle"))
        w.event("depleted", u.id, target=n.id)
        return
    if livestock and n.id in livestock.animals and (goal != n.pos or not livestock.work(w, u, n.id)):
        u.assign(Order(u.id, "idle"))
        return
    p, api = w.players[u.owner], accelerator()
    base = None if api is None else api.labor(p.rates[n.kind], s.work_multiplier)
    if base is None:
        base = round(p.rates[n.kind] * s.work_multiplier * 1000000)
    added = base if harvest is None else harvest.work(w, u, n, base, space=capacity - u.cargo)
    # A yield node converts site stock to cargo itself; ``collected`` stays the cargo loaded.
    converts = harvest is not None and harvest.yields(n)
    if api is not None:
        if converts:
            api.skip("gather", "yield_conversion")
        else:
            before = n.amount
            if api.gather(p, u, n, RESOURCES.index(n.kind), added, w.hz, capacity):
                if harvest is not None and n.amount != before:
                    harvest.on_collect(w, u, n, before - n.amount)
                return
    u.work += added
    units = min(capacity - u.cargo, u.work // (w.hz * 1000000))
    units = harvest.draw(w, u, n, units) if converts else min(n.amount, units)
    if units:
        u.work -= units * w.hz * 1000000
        u.cargo_kind = n.kind
        u.cargo += units
        if not converts:
            n.amount -= units
        p.log_cost("collected", _bundle(n.kind, units))
        if harvest is not None and not converts:
            harvest.on_collect(w, u, n, units)


def plan(w, u, moves):
    if u.order.verb == "drop":
        if not u.cargo or _deliver(w, u, moves):
            u.assign(Order(u.id, "idle"))
        return
    if u.order.verb == "gather":
        _collect(w, u, moves)
        return
    host = w.units.get(u.order.target)
    boarding = u.order.verb == "board"
    if not host or (not boarding and (not host.builders_needed or host.owner != u.owner
                                      or not _can_build(w, u, w.spec(host), host))):
        u.assign(Order(u.id, "idle"))
        return
    target = w.spec(host)
    wall = not boarding and one_cell_wall(target, w.rules)
    limit = wall_work_limit(w.grid.rows) if wall else .9
    if boarding and target.transport:
        _board_transport(w, u, host, moves)
        return
    if boarding and not target.transport and w.spec(u).medium == "water" and target.medium == "water":
        if select_dropoff(w, u, [host], moves, reach=0.9) is None:
            return
    elif separation(u, host, w.spec(u), target) > limit:
        goal, radius = contact_goal(u, host, target)
        travel(w, u, goal, .8 + w.spec(u).radius + radius, moves,
               wall_reach=limit + w.spec(u).radius if wall else 0.)
        return
    if boarding:
        if host.capacity_used < (target.transport or target.garrison):
            host.capacity_used += 1
            u.inside = host.id
            w.event("boarded", u.id, carrier=host.id)
        else:
            w.event("full", u.id, carrier=host.id)
        u.assign(Order(u.id, "idle"))
        return
    construction = _system(w, "construction")
    work = 1 if construction is None else construction.contribute(w, u, host)
    # Record executed work, not approach, intent, or the target in a public order.
    # Reseeding uses the same construction signal. Both objects must be in sight.
    if construction is None or construction.working(w, u, host):
        for observer in w.players.values():
            if u.id in observer.visible and host.id in observer.visible:
                observer.work_seen[u.id] = host.id
    if not work:
        return
    host.builders_needed -= 1
    if host.renewing:
        # Sowing costs time and resources. It does not repair structural damage.
        if host.builders_needed == 0:
            node = w.nodes[host.resource_id]
            node.amount = w.players[host.owner].supplies[host.kind][1]
            host.renewing = False
            w.renewed[u.owner,host.kind] += 1
            w.event("renewed",host.id,owner=u.owner,kind_name=host.kind,amount=node.amount)
            if construction is not None:
                construction.completed(w, host)
            harvest = _tracked(w, node)
            if harvest is not None:
                harvest.on_renew(w, node, node.amount)
            for v in w.units.values():
                if v.mine == node.id:
                    v.work = 0
                    v.mine = 0
            if (harvest.allowed(w, u, node) if harvest is not None
                    else node.kind in w.spec(u).gathers and w.spec(u).medium == target.medium):
                _assign_gather(u, Order(u.id, "gather", node.id), reset=True)
            else:
                u.assign(Order(u.id, "idle"))
        return
    api, ticks = accelerator(), max(w.ticks(target.seconds), 1)
    hp = None if api is None else api.raise_hp(host.hp, target.hp, ticks)
    host.hp = min(target.hp, host.hp + (target.hp - 1) / ticks) if hp is None else hp
    if not host.builders_needed:
        if construction is not None:
            construction.completed(w, host)
        w.players[host.owner].housing += target.housing
        host.hp = round(host.hp, 6)
        w.event("constructed", host.id, owner=u.owner, kind_name=target.name, pos=host.pos)
        w.constructed[u.owner, host.kind] += 1
        if target.name in w.rules.supplies:
            kind, amount = w.players[host.owner].supplies[target.name]
            nid = w.resource(kind, host.pos, amount, medium=target.medium, farm=host.id)
            node = w.nodes[nid]
            harvest = _tracked(w, node)
            if (harvest.allowed(w, u, node) if harvest is not None
                    else kind in w.spec(u).gathers and w.spec(u).medium == target.medium):
                _assign_gather(u, Order(u.id, "gather", nid), reset=True)
            else:
                u.assign(Order(u.id, "idle"))
        else:
            u.assign(Order(u.id, "idle"))


def _convert_units(w, p, before):
    """Move this seat's units and paid queues to its new definitions. Returns the changed ids."""
    kernel = research_kernel()
    if kernel is not None and (native := kernel.convert(w, p, before)) is not None:
        return native
    changed = []
    for actor in w.units.values():
        if actor.owner == p.slot.id:
            old = before[actor.kind]
            actor.kind = upgraded(w, p, actor.kind)
            new = p.types[actor.kind]
            if old != new:
                changed.append(actor.id)
            if old.hp != new.hp:
                actor.hp = max(1, new.hp*actor.hp/old.hp)
            p.pop += new.pop-old.pop
            if not actor.builders_needed:
                p.housing += new.housing - old.housing
            # A unit queued before this upgrade retains its paid cost and training time.
            for job in actor.queue:
                if job.item in p.types:
                    job.item = upgraded(w, p, job.item)
                    pop = p.types[job.item].pop
                    p.reserved += pop - job.pop
                    job.pop = pop
    return changed


def _complete_tech(w, p, tech):
    before = p.types
    before_supplies = p.supplies
    p.techs.append(tech.name)
    w._configure(p)
    if tech.new_age:
        p.age = tech.new_age
        w.ages[p.slot.id][p.age] = w.tick
    changed = _convert_units(w, p, before)
    w.peak_pop[p.slot.id] = max(w.peak_pop[p.slot.id], p.pop)
    w.event("researched", 0, owner=p.slot.id, item=tech.name, age=p.age)
    bursts = _system(w, "bursts")
    if bursts is not None:
        bursts.upgraded(w, tech.name, changed)
    harvest = _system(w, "harvest")
    if harvest is not None:
        harvest.on_supply_upgrade(w, p, tech.name, before_supplies, p.supplies)


def produce(w):
    api = accelerator()
    # Only its own building ever pops a queue, so all heads can count down together.
    counted = api is not None and api.clocks([u.queue[0] for u in w.units.values() if u.queue])
    for u in list(w.units.values()):
        if not u.queue:
            continue
        p = w.players[u.owner]
        job = u.queue[0]
        if job.ticks > 0 and not counted:
            job.ticks -= 1
        if job.ticks:
            continue
        if job.item in w.rules.techs:
            _complete_tech(w, p, p.definitions[job.item])
        else:
            name = upgraded(w, p, job.item)
            item = p.types[name]
            if p.pop + item.pop > p.limit:
                continue
            host_spec = w.spec(u)
            shelter = _system(w, "shelter")
            if shelter and shelter.modes.get(u.id) == 1:
                if not shelter.admits(w, u, p, item):
                    continue  # Keep paid job and population reservation while full.
                uid = w.spawn(u.owner, name, u.pos, _producer=u)
            else:
                cells = w.grid.around(u.pos, 2.5+host_spec.footprint/2, item.medium, _occupied(w), p.slot.facing or 1)
                if host_spec.medium == "water" and host_spec.footprint and item.medium == "water":
                    berths = adjacent_berths(w.grid, u, host_spec, item.medium)
                    cells = [pt for pt in cells if (floor(pt[0]), floor(pt[1])) in berths]
                if not cells:
                    continue
                uid = w.spawn(u.owner, name, cells[0])
            w.produced[u.owner, name] += 1
            w.event("trained", u.id, owner=u.owner, kind_name=name, target=uid)
            construction = _system(w, "construction")
            if construction is not None and not w.units[uid].inside:
                construction.trained(w, u, w.units[uid])
        p.reserved -= job.pop
        u.queue.pop(0)


def on_death(w, u, source):
    p = w.players[u.owner]
    for job in u.queue:
        p.reserved -= job.pop
        _record(p, "interrupted", job.spent)
        w.event("interrupted", u.id, item=job.item)
    if u.cargo:
        _record(p, "lost", _bundle(u.cargo_kind, u.cargo))
    if u.kind in w.rules.supplies:
        for node in w.nodes.values():
            if node.farm == u.id:
                lost, node.amount = node.amount, 0
                # The one place a field's stock is lost, for deaths and endgame clearing alike.
                harvest = _tracked(w, node)
                if harvest is not None:
                    harvest.on_destroy(w, node, lost)
                # The owner knows it lost a field even if it also lost sight
                # of the tile. Preserve the zero balance for the last delivery.
                p.resources[node.id] = (node.id, node.kind, node.pos, 0, node.medium, w.tick)
    if u.capacity_used:
        if not w.spec(u).transport:
            _unload(w, u, None)
        for passenger in list(w.units.values()):
            if passenger.inside == u.id:
                passenger.x, passenger.y = u.pos
                w.kill(passenger, source, "carrier_lost")


LEDGER = ("collected", "delivered", None, "lost", "refund", "spent", "trade_in", "trade_out",
          "objective_in")


def _balanced(api, p, own):
    """Ask Rust for the double-entry check of one seat. None: use the Python checks."""
    rows = []
    for i, kind in enumerate(RESOURCES):
        held = sum(v.cargo for v in own if v.cargo_kind == kind)
        rows += (p.stock[i], p.slot.stock[i],
                 *(held if name is None else p.totals.get(name, (0, 0, 0, 0))[i] for name in LEDGER))
    return api.balanced(rows)


def audit(w):
    """Double-entry checks, independent of whether tracing is enabled."""
    api = accelerator()
    for k, p in w.players.items():
        own = [v for v in w.units.values() if v.owner == k]
        reserved = sum(job.pop for u in own for job in u.queue)
        if p.reserved != reserved or p.pop != sum(w.spec(u).pop for u in own):
            raise AssertionError("population mismatch")
        if p.housing != sum(w.spec(u).housing for u in own if not u.builders_needed):
            raise AssertionError("housing mismatch")
        balanced = None if api is None else _balanced(api, p, own)
        # The Python checks below also name the entry that Rust found to be wrong.
        for i, kind in enumerate(() if balanced else RESOURCES):
            def metric(name):
                return p.totals.get(name, (0, 0, 0, 0))[i]
            held = sum(v.cargo for v in own if v.cargo_kind == kind)
            if metric("collected") != metric("delivered") + held + metric("lost"):
                raise AssertionError(f"unaccounted cargo for {k} {kind}")
            if (p.stock[i] < 0 or p.stock[i] != p.slot.stock[i] + metric("delivered")
                    + metric("refund") - metric("spent")
                    + metric("trade_in") - metric("trade_out") + metric("objective_in")):
                raise AssertionError(f"unbalanced {kind} for {k}")
            if metric("trade_in") < 0 or metric("trade_out") < 0:
                raise AssertionError(f"negative trade ledger for {k} {kind}")
        if balanced is False:
            raise AssertionError(f"native and Python audits disagree for {k}")
        for u in own:
            if u.hp <= 0 or u.hp > w.spec(u).hp + .00001 or (u.inside and u.inside not in w.units):
                raise AssertionError(f"invalid entity {u.id}")
            if not u.inside and not w.spec(u).footprint and not w.grid.allows(u.pos, w.spec(u).medium):
                raise AssertionError(f"invalid position {u.id}")
    systems = getattr(w, "systems", None)
    if systems is not None:
        systems.audit(w)
