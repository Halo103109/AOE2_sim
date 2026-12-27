"""Opt-in exploration by a built-in scout on a fixed diagnostic map.

The controller can read only the public seat observation and its exploration
mask. In particular, it may not read the full map, the true resource
locations, hidden enemy homes, or the referee's route cache.
"""
from __future__ import annotations

from math import dist

from ..model import Order


def _target(grid, home, scout, phase):
    """Aim first at unexplored cells near home. Vary ties to avoid a stuck edge."""
    hx, hy = map(int, home)
    radius = min(32, max(grid.width, grid.height))
    choices = []
    for y in range(max(0, hy-radius), min(grid.height, hy+radius+1)):
        row = grid.explored[y]
        for x in range(max(0, hx-radius), min(grid.width, hx+radius+1)):
            if row[x] == "0":
                p = x+.5, y+.5
                choices.append((dist(home, p) + dist(scout.pos, p)*.25, p))
    if not choices:
        return None
    choices.sort()
    # A small rotation periodically probes another nearby boundary instead
    # of sending a unit to one blocked point forever.
    return choices[(phase*11) % min(32, len(choices))][1]


def explore(gov, view, batch):
    """Replace only a guard intent for one scout. Keep defense and paid trips."""
    if view.stock[1] >= 60 or any(n[1] == "wood" and n[3] and n[4] == "land" for n in view.resources):
        return batch
    if any(enemy.owner not in view.allies for enemy in view.visible):
        return batch
    if not any(u.kind == gov.book["worker"] and not u.inside and not u.cargo
               and u.order.verb == "idle" for u in view.own):
        return batch
    proposed = {o.actor: o for o in batch}
    for u in sorted(view.own, key=lambda row: row.id):
        if u.kind != "scout" or u.inside or not u.finished:
            continue
        intent = proposed.get(u.id, u.order)
        if intent.verb not in ("idle", "guard") or u.order.verb not in ("guard", "idle", "move"):
            continue
        goal = _target(gov.grid, gov.home, u, view.tick//(10*view.hz))
        if not goal:
            return batch
        batch = tuple(o for o in batch if o.actor != u.id)
        new = Order(u.id, "move", point=goal)
        return batch if new == u.order else (*batch, new)
    return batch


def find_food(gov, view, batch):
    """Opt in to scouting for a first land food source on a fixed opening.

    The baseline sends a lone scout farther than 12 tiles from home on a
    sweep. Only replace that blind sweep or a guard order. A real contact,
    recent enemy memory, a paid trip, or an existing attack takes priority.
    """
    worker = gov.book["worker"]
    kinds = gov._profile[0]  # Same civilization and current technology choices as Governor.
    if (view.tick >= 180 * view.hz or view.stock[0] >= kinds[worker].cost[0]
            or any(kind == "food" and amount and medium == "land"
                   for _, kind, _, amount, medium, _ in view.resources)):
        return batch
    if (any(enemy.owner not in view.allies for enemy in view.visible)
            or any(e.owner not in view.allies and view.tick-e.tick < 45*view.hz for e in view.memory)):
        return batch
    proposed = {o.actor: o for o in batch}
    if not any(u.kind == worker and not u.inside and not u.cargo and u.order.verb == "idle"
               and u.id not in proposed for u in view.own):
        return batch
    for u in sorted(view.own, key=lambda row: row.id):
        if (u.kind != "scout" or u.inside or not u.finished
                or u.order.verb not in ("idle", "guard", "move")):
            continue
        intent = proposed.get(u.id, u.order)
        if intent.verb == "assault":
            # A coordinated attack is not the lone scout's blind sweep.
            if dist(u.pos, gov.home) <= 12 or any(
                    other.id != u.id and not other.inside and not s.gathers and s.speed and s.attack
                    and s.medium == "land" for other in view.own for s in (kinds[other.kind],)):
                continue
        elif intent.verb not in ("idle", "guard"):
            continue
        goal = _target(gov.grid, gov.home, u, view.tick//(10*view.hz))
        if not goal:
            return batch
        others = tuple(o for o in batch if o.actor != u.id)
        new = Order(u.id, "move", point=goal)
        return others if new == u.order else (*others, new)
    return batch
