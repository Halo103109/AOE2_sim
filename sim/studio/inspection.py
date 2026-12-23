"""Read-only unit details for the trusted local referee overlay.

``details`` reads both seats' private orders, so its result must never be sent to an
individual seat. It reports state the engine has already recorded and never refreshes
sight, fills a cache, draws randomness or plans a path. Between ``World.step`` and the
next observation, sight is therefore that of the last planning pass.

Each living unit has an entry with an ``action``. Other keys are absent when they do
not apply:

``cooldownTicks``  ticks until the weapon has reloaded, with or without a target.
``windupTicks``    ticks until the current aim is complete. After a shot this clock runs
                   alongside the reload, so the next shot waits for the larger of the two.
``aimPoint``       current center of the live target, not a predicted interception.
``destination``    where the unit is walking. Absent while it aims or works in place.
``targetKind``     unit type, or the resource kind of a gathering site.
``targetOwner``    seat of the target. Absent for neutral resources.
"""
from __future__ import annotations

from math import hypot

from ..combat import separation

_EPS = 1e-8
_BUILD_REACH = .9  # economy.plan: a builder this close works instead of walking


def details(world) -> dict[tuple[int, int], dict]:
    """Map ``(owner, Own.id)`` to JSON-safe details, without changing ``world``."""
    return {(u.owner, u.id): _unit(world, u) for u in world.units.values()}


def _unit(w, u):
    # World.step skips these units: whatever order they hold is not being carried out.
    if u.inside:
        return {"action": "garrisoned"}
    if u.builders_needed:
        return {"action": "renewing" if u.renewing else "foundation"}
    if w.players[u.owner].defeated:
        return {"action": "defeated"}
    verb = u.order.verb
    if verb == "move":
        out = _row("move", _route_end(u) or u.order.point)
    elif verb in ("gather", "drop"):
        out = _gathering(w, u)
    elif verb in ("finish", "repair", "heal", "board"):
        out = _task(w, u)
    elif verb in ("attack", "assault", "guard", "idle", "patrol"):
        out = _combat(w, u)
    else:
        # Trade and relic targets are module handles, not units. Report the walk only.
        out = _row(verb, _route_end(u))
    if u.ready > w.tick:
        out["cooldownTicks"] = int(u.ready - w.tick)
    return out


def _point(pos):
    return [float(pos[0]), float(pos[1])]


def _row(action, destination=None):
    out = {"action": action}
    if destination is not None:
        out["destination"] = _point(destination)
    return out


def _target(out, kind, pos, owner=0):
    out["targetKind"] = kind
    out["aimPoint"] = _point(pos)
    if owner:
        out["targetOwner"] = int(owner)
    return out


def _route_end(u):
    return u.path[-1] if u.path else None


def _spec(w, u):
    # World.spec can fill the aura cache. Auras never change the geometry used here.
    return w.players[u.owner].types[u.kind]


def _gap(w, u, other):
    return separation(u, other, _spec(w, u), _spec(w, other))


def _combat(w, u):
    """Explicit attacks, and targets the engine itself acquired for other orders."""
    p = w.players[u.owner]
    explicit = u.order.verb == "attack"
    key = u.order.target if explicit else u.focus
    foe = w.units.get(key) if key in p.visible else None
    if foe is None or foe.inside:
        return _without_target(w, u, p)
    if u.aiming == key:
        # A path left from the approach can remain here, so it proves no movement.
        out = _row("attack")
        if u.windup > w.tick:
            out["windupTicks"] = int(u.windup - w.tick)
    elif (end := _route_end(u)) is not None:
        close = _gap(w, u, foe) < _spec(w, u).minimum - _EPS
        out = _row("back_off" if close else "pursue", end)
    else:
        out = _row(u.order.verb)
    return _target(out, foe.kind, foe.pos, foe.owner)


def _without_target(w, u, p):
    """Mirror the movement combat.plan performs when it has no target."""
    verb, key = u.order.verb, u.order.target
    if verb == "attack":
        # Out of sight, the unit walks to the last seen position and knows no more.
        # A target still marked visible has just died or boarded: nothing is left.
        if (key not in p.visible and key in p.memory and u.last_target
                and _spec(w, u).speed):
            return _row("search", u.last_target)
        return _row("idle")
    posture = w.systems.posture if w.systems is not None else None
    if posture and u.id in posture.anchors:
        return _row("return", posture.anchors[u.id])
    if verb == "patrol":
        return _row("patrol", posture.destination(u) if u.id in posture.routes else None)
    return _row(verb, u.order.point if verb == "assault" else None)


def _gathering(w, u):
    if u.order.verb == "drop" or u.cargo and u.returning:
        # The engine records the route, not the chosen depot. Do not guess one.
        return _row("deliver", _route_end(u))
    node = w.nodes.get(u.order.target)
    known = w.players[u.owner].resources.get(u.order.target)
    if node is None or known is None:
        return _row("idle")
    farm = w.units.get(node.farm)
    animal = w.livestock.animals.get(node.id) if w.livestock else None
    goal = known[2] if animal else node.pos
    reach = 1 + (_spec(w, farm).footprint/2 if farm else 0)
    near = hypot(u.x-goal[0], u.y-goal[1]) <= reach + _EPS
    if not node.amount and (near or not known[3]):
        return _row("deliver" if u.cargo else "idle")
    out = _row("gather") if near else _row("approach", _route_end(u) or goal)
    if node.amount:
        _target(out, node.kind, node.pos, farm.owner if farm else animal.keeper if animal else 0)
    return out


def _task(w, u):
    """Construction, repair, healing and boarding, all aimed at a friendly unit."""
    verb, key = u.order.verb, u.order.target
    if verb == "heal":  # The only one of these orders to keep a seat-local handle.
        key = w.players[u.owner].identities.get(key, key)
    other = w.units.get(key)
    if (other is None or other.inside
            or bool(other.builders_needed) != (verb == "finish") and verb != "heal"
            or other.owner != u.owner and verb != "heal"):
        return _row("idle")
    if verb == "board":
        out = _row("board", _route_end(u))
    else:
        if verb == "finish":
            reach = _BUILD_REACH
        elif verb == "repair":
            reach = w.construction._repair_range
        else:
            reach = w.battlefield.healers[u.kind].range
        if _gap(w, u, other) > reach + _EPS:
            out = _row("approach", _route_end(u))
        else:
            out = _row("build" if verb == "finish" else verb)
    return _target(out, other.kind, other.pos, other.owner)
