"""Experimental native reactions. Read only the acting seat's public facts.

The numeric settings are script state. Timing, sampling, distances and the
choice of evasive steps are model assumptions, reported when exercised.
"""
from hashlib import blake2s
from math import dist, hypot

from ..posture import eligible, STAND, PASSIVE
from .language import ScriptError


def configure(service, f, operands):
    key, value = map(f.num, operands)
    if key not in (0, 1) or not 0 <= value <= 100:
        raise ScriptError("invalid difficulty parameter or value")
    service.mem.setdefault("difficulty", {})[key] = value


def _respond(service, actor, tick, key, value):
    # Counter-based sampling. No draw from either the script or the world RNG.
    if value in (0, 100):
        return value == 0
    data = f"{service.seed}/{service.view.owner}/{actor}/{tick}/{key}".encode()
    return int.from_bytes(blake2s(data, digest_size=4).digest(), "little") % 100 >= value


def _step(service, unit, source, *, sideways):
    dx, dy = unit.pos[0]-source[0], unit.pos[1]-source[1]
    length = hypot(dx, dy)
    if length < 1e-8:
        return
    dx, dy = dx/length, dy/length
    if sideways:
        dx, dy = -dy, dx
    grid = service.bank.gov.grid
    spec = service.bank.types[unit.kind]
    for sign in ((1, -1) if sideways else (1,)):
        point = (unit.pos[0]+sign*dx, unit.pos[1]+sign*dy)
        if grid.contains(point) and grid.straight(unit.pos, point, spec.medium):
            return point


def _dodge(service, f, u, value, cues):
    for tick, kind, source in cues:
        code = service.catalog.ids.get(kind)
        if code is None or code not in service.catalog.classes:
            f.approximate("reaction:unknown-shooter-class")
        heavy = (service.catalog.classes.get(code) in (913, 954)
                 and service.catalog.base.get(code, code) not in (279, 542))
        # At 100 the ordinary first projectile does not prompt early movement.
        # A previous observed hit of this kind permits a response on the next volley.
        hit = any(uid == u.id and shot == kind and tick-10*service.view.hz < at < tick
                  for at, _, shot, _, _, uid in service.view.threats)
        if not (heavy or hit or value != 100):
            continue
        f.approximate("reaction:dodge")
        if heavy or hit or _respond(service, u.id, tick, 1, value):
            point = _step(service, u, source, sideways=True)
            if point:
                return point


def _maintain(service, f, u, value):
    spec = service.bank.types[u.kind]
    # Only automatic ranged fire. Retreat during reload to avoid a policy
    # that cancels every windup at short range.
    if not spec.projectile or spec.reach <= 1 or u.ready <= service.view.tick:
        return
    near = [(dist(u.pos, e.pos), e.id, e.pos) for e in service.bank.enemies
            if service.bank.public_types[e.kind].speed]
    if not near:
        return
    distance, _, source = min(near)
    if distance > max(spec.minimum + 1, spec.reach * .75):
        return
    f.approximate("reaction:maintain-distance")
    if not f.sn.get(247, 0) and _respond(service, u.id, service.view.tick, 0, value):
        return _step(service, u, source, sideways=False)


def react(service, f):
    settings = service.mem.get("difficulty")
    if not settings or not hasattr(service.view, "warnings"):
        return {}
    cues = {}
    if 1 in settings and service.view.warnings:
        previous = service.mem.get("last_warning", -1)
        for tick, actor, kind, point in service.view.warnings:
            if tick > previous:
                cues.setdefault(actor, []).append((tick, kind, point))
        service.mem["last_warning"] = service.view.tick
    distance = settings.get(0, 100)
    if not cues and (distance == 100 or not service.bank.enemies):
        return {}
    orders = {}
    for u in service.view.own:
        if (u.id in service.bank.sent or u.id in service.stance_updates
                or u.id in service.explorers or u.order.verb != "idle"
                or u.inside or not u.finished or u.stance in (STAND, PASSIVE)
                or not eligible(service.bank.types[u.kind])):
            continue
        point = None
        if u.id in cues:
            point = _dodge(service, f, u, settings[1], cues[u.id])
        reason = "dodge"
        if not point and distance < 100 and service.bank.enemies:
            reason = "maintain"
            point = _maintain(service, f, u, distance)
        if point and service.bank.send(u, "move", point=point):
            orders[u.id] = reason
    return orders
