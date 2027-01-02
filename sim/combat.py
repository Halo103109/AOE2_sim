"""Spatial steering and simultaneous damage. No controller or policy dependencies."""
from __future__ import annotations

from collections import defaultdict
from math import cos, floor, hypot, sin, ulp

from .map import accelerator
from .posture import PASSIVE, STAND, advancing, can_reply
from .model import Order, Shot

try:
    from .native.combat import current as settlement
except ModuleNotFoundError as exc:
    # A reduced Python-only distribution may omit the optional package.
    if exc.name not in (__package__ + ".native", __package__ + ".native.combat"):
        raise

    def settlement():
        return None

_Q = 1 << 28


def _step_x(x, delta, axis, width):
    """Resolve near-half-tick x increments in the shared local frame."""
    if axis:
        xq = float(x) * _Q  # World.spawn also accepts integer map coordinates.
        if xq.is_integer():
            local = axis * delta * _Q
            if abs(local - floor(local) - 0.5) <= ulp(float(width)) * _Q:
                nx = (int(xq) + axis * round(local)) / _Q
                return nx + axis / _Q if nx.is_integer() else nx
    return x + delta


def damage(a, b):
    """Paired classes when available. Otherwise use the profile's group bonuses."""
    if a.attacks and b.armors:
        defense = dict(b.armors)
        return max(1, sum(max(0, attack - defense[k])
                          for k, attack in a.attacks if k in defense))
    base = max(0, a.attack - (b.shield if a.pierce else b.armor))
    return max(1, base + sum(v for k, v in a.bonus if k in (b.group, b.name)))


def separation(a, b, sa, sb):
    """Approximate shortest range from the edge of one hit box to another."""
    dx, dy = abs(a.x-b.x), abs(a.y-b.y)
    width = (sa.footprint + sb.footprint) / 2
    height = ((sa.footprint_height or sa.footprint) + (sb.footprint_height or sb.footprint)) / 2
    radius = (0 if sa.footprint else sa.radius) + (0 if sb.footprint else sb.radius)
    return max(0., hypot(max(0., dx-width), max(0., dy-height))-radius)


def contact_goal(u, target, spec):
    """Aim at the nearest internal tile center along a non-square edge."""
    if not spec.footprint:
        return target.pos, spec.radius
    if not spec.footprint_height:
        return target.pos, spec.footprint/2
    def near(x, center, width):
        r = (width-1)/2
        return min(max(x, center-r), center+r)
    return (near(u.x, target.x, spec.footprint), near(u.y, target.y, spec.footprint_height)), .5


def armed(unit, spec):
    return spec.attack and not unit.builders_needed and (not spec.needs_crew or unit.capacity_used)


def can_target(sa, sb):
    """Melee troops cannot engage ships across the coastline."""
    return sa.medium == sb.medium or sa.reach >= 1 or bool(sb.footprint)


def can_fire(a, b, sa, sb):
    return (armed(a, sa) and can_target(sa, sb)
            and sa.minimum - 1e-8 <= separation(a, b, sa, sb) <= sa.reach + 1e-8)


def _target(w, u, spec, reactions=None):
    p = w.players[u.owner]
    if u.order.verb == "attack":
        return w.units.get(u.order.target) if u.order.target in p.visible else None
    if not armed(u, spec) or reactions and reactions.stance(u) == PASSIVE:
        return None
    fixed = u.order.verb == "guard" or reactions and reactions.stance(u) == STAND
    if u.focus in p.visible:
        target = w.units.get(u.focus)
        if target and not reactions:
            if u.order.verb == "assault" or can_fire(u, target, spec, w.spec(target)):
                return target
        elif target and not target.inside and not w.allied(u.owner, target.owner):
            them = w.spec(target)
            shooting = can_fire(u, target, spec, them)
            if ((shooting or not fixed and can_target(spec, them))
                    and reactions.within(u, target, shooting)):
                return target
    best = None
    score = None
    for key in p.visible:
        other = w.units.get(key)
        if not other or other.inside or w.allied(u.owner, other.owner):
            continue
        them = w.spec(other)
        dist = separation(u, other, spec, them)
        if reactions and not reactions.within(u, other, spec.minimum <= dist <= spec.reach):
            continue
        if fixed:
            if not spec.minimum - 1e-8 <= dist <= spec.reach + 1e-8:
                continue
        elif dist > max(spec.sight, spec.reach):
            continue
        if not can_target(spec, them):
            continue
        # Siege prefers structures. Everyone else defends against nearby troops first.
        rank = (bool(them.footprint) != (spec.group == "siege"), dist, other.hp, key)
        if score is None or rank < score:
            score, best = rank, other
    return best


def release(w, committed):
    """Acquire at the tick boundary after movement, just before firing.

    Range and cooldown were checked on the common observation. A projectile
    released at t with a flight time of N ticks aims at the position at t. At
    impact the target has made exactly N further moves, never N+1.
    """
    systems = getattr(w, "systems", None)
    if committed and (kernel := settlement()) is not None:
        kernel.prepare(committed)
    if systems and systems.bursts:
        systems.bursts.release(w)
    for u, target, spec, them in committed:
        _launch(w, u, target, spec, them)


def _launch(w, u, target, spec, them):
    systems = getattr(w, "systems", None)
    bursts = systems.bursts if systems else None
    if bursts and u.kind in bursts.weapons:
        if not bursts.begin(w, u, target, spec, them):
            return
    else:
        volley = systems.volley if systems else None
        shots = volley.count(w, u, spec) if volley else spec.shots + u.capacity_used // 2
        if not shots or not shoot(w, u, target, spec, them, shots):
            return
    if systems and systems.posture and systems.posture.return_fire:
        systems.posture.launch(w, u, target, spec)
        if u.order.verb == "move":
            w.event("move_return_fire", u.id, target=target.id)
    if systems and systems.incoming:
        systems.incoming.strike(w, u, target)
        if spec.projectile:
            systems.incoming.launch(w, u, target)
    u.aiming = target.id
    if systems and systems.timing:
        systems.timing.fired(w, u, spec)
    else:
        u.ready = w.tick + w.ticks(spec.reload)
        u.windup = w.tick + w.ticks(spec.windup)
    if bursts:
        bursts.hold(w, u)


def shoot(w, u, target, spec, them, shots, mark=None):
    """Release shots together. ``mark`` names their burst segment. False: no known aim."""
    systems = getattr(w, "systems", None)
    missiles = systems.projectiles if systems and spec.projectile else None
    weapon = missiles.weapon(u.kind) if missiles else None
    if weapon is not None:
        return missiles.launch(w, u, target, spec, them, shots, weapon, mark)
    _standard_shots(w, u, target, spec, them, shots, mark)
    return True


def marks(shot):
    """Event fields of a burst segment's shot. Empty for every ordinary shot."""
    burst = getattr(shot, "burst", None)
    return {} if burst is None else {"burst": burst, "segment": shot.segment}


def _standard_shots(w, u, target, spec, them, shots, mark=None):
    d = separation(u, target, spec, them)
    delay = max(1, w.ticks(d/spec.projectile)) if spec.projectile else 0
    reach = (them.footprint / 2 if them.footprint else them.radius) + .2
    bf = getattr(w, "battlefield", None)
    shot_cls = Shot
    if bf is not None:
        try:
            from .battlefield import Battlefield, FieldShot
        except ModuleNotFoundError as exc:
            if exc.name == f"{__package__}.battlefield":
                bf = None
            else:
                raise
        else:
            if not isinstance(bf, Battlefield):
                bf = None
            elif u.kind in bf.weapons:
                shot_cls = FieldShot
    kernel = settlement()
    nominal = kernel.nominal(w, bf, u, target, spec, them) if kernel is not None else None
    # Chance belongs to the attacker. Firing elsewhere does not shift this stream.
    for _ in range(shots):
        u.shot_no += 1
        hit = spec.accuracy == 1 or w.rng(f"shot:{u.id}").random() < spec.accuracy
        if nominal is not None:
            base = nominal if hit else 0
        else:
            base = damage(spec, them) if hit else 0
            if bf is not None:
                base = bf.adjust(w, u, target, base)
        if shot_cls is Shot:
            shot = Shot(w.tick+delay, u.id, u.owner, u.kind, target.id,
                        base, target.pos, reach if spec.projectile else -1)
        else:
            shot = shot_cls(w.tick+delay, u.id, u.owner, u.kind, target.id,
                            base, target.pos, reach if spec.projectile else -1, spec)
        w.shots.append(mark.shot(shot, spec) if mark else shot)
    w.event("fire", u.id, target=target.id, shots=shots, impact=w.tick+delay,
            aim=target.pos, flight_ticks=delay, **(mark.fields if mark else {}))


def _pursue(w, u, target, spec, them, previous, d, moves):
    """Track at most one step of observed retreat, using no opposing intents."""
    goal, radius = contact_goal(u, target, them)
    stop = spec.reach+spec.radius+radius
    if previous is not None and not them.footprint:
        dx, dy = target.x-previous[0], target.y-previous[1]
        length = hypot(dx, dy)
        if length > 1e-8:
            # Keep the transverse component: a purely radial projection can
            # strand a diagonal pursuit just outside reach for many ticks.
            scale = min(1., spec.speed/(length*w.hz))
            predicted = target.x+dx*scale, target.y+dy*scale
            future = hypot(predicted[0]-u.x, predicted[1]-u.y)
            if (future > max(stop, hypot(target.x-u.x, target.y-u.y)) + 1e-8
                    and w.routes[u.owner].straight(goal, predicted, them.medium)):
                goal = predicted
    # travel() clears the order upon arrival. Do not call it for an in-range hold.
    if d > spec.reach + 1e-8 or (not them.footprint and goal != target.pos):
        travel(w, u, goal, stop, moves)


def _reply(w, u, spec, posture):
    """Select a visible, in-range shooter without replacing or chasing off the route."""
    handles = posture.replies.pop(u.id, None)
    if (not handles or posture.stance(u) == PASSIVE or not can_reply(spec)
            or u.ready > w.tick + w.ticks(spec.windup)):
        return None
    p = w.players[u.owner]
    choices = []
    for handle in handles:
        uid = p.identities.get(handle)
        if uid not in p.visible:
            continue
        other = w.units.get(uid)
        if other is None or other.inside or w.allied(u.owner, other.owner):
            continue
        # A retreat, side-step or completed move never becomes an attack-move.
        if not advancing(u, other.pos):
            continue
        them = w.spec(other)
        if can_fire(u, other, spec, them):
            choices.append((uid != u.aiming, separation(u, other, spec, them), handle, other))
    if not choices:
        return None
    _, _, handle, target = min(choices)
    # Hold only through the normal wind-up. All simultaneous threats are
    # coalesced into this one response. A later release can start a new one.
    posture.replies[u.id] = {handle}
    return target


def plan(w, u, moves, committed):
    spec = w.spec(u)
    order = u.order
    systems = getattr(w, "systems", None)
    reactions = systems.posture if systems and order.verb != "attack" else None
    if order.verb == "move":
        target = _reply(w, u, spec, reactions) if reactions and reactions.return_fire else None
        if target is None:
            if reactions and reactions.return_fire and u.focus:
                u.windup = u.aiming = u.focus = 0
                u.last_target = None
            travel(w, u, order.point, 0., moves)
            return
    else:
        target = _target(w, u, spec, reactions)
    if not target:
        u.windup = u.aiming = u.focus = 0
        if reactions and u.id in reactions.anchors:
            travel(w, u, reactions.anchors[u.id], 0., moves, post=True)
        elif order.verb == "patrol":
            travel(w, u, reactions.destination(u), 0., moves, post=True)
        elif order.verb == "assault":
            travel(w, u, order.point, 0., moves)
        elif order.verb == "attack":
            # A vanished object gives no remote position or death information.
            if order.target in w.players[u.owner].memory and spec.speed and u.last_target:
                travel(w, u, u.last_target, .1, moves)
            else:
                guard = systems.modules.get("building_guard") if systems else None
                resume = guard is not None and guard.resumes(u, spec)
                u.assign(Order(u.id, "guard" if resume else "idle"))
                if resume:
                    w.event("guard_resumed", u.id)
        return
    previous = u.last_target if u.focus == target.id else None
    if u.focus != target.id and getattr(w, "systems", None) and w.systems.incoming:
        w.systems.incoming.focus(u, target)
    u.focus = target.id
    u.last_target = target.pos
    them = w.spec(target)
    if not armed(u, spec):
        u.aiming = u.windup = 0
        return
    mobile = spec.speed and order.verb not in ("guard", "move") and not (
        reactions and reactions.stance(u) == STAND)
    d = separation(u, target, spec, them)
    if d < spec.minimum - 1e-8 or d > spec.reach + 1e-8:
        guard = systems.modules.get("building_guard") if systems and order.verb == "attack" else None
        if guard and guard.departed(u, target, spec, d):
            u.assign(Order(u.id, "guard"))
            w.event("guard_resumed", u.id, reason="castle_range_exit")
            return
        u.aiming = u.windup = 0
        if mobile:
            if reactions:
                reactions.pursuing(u)
            if d < spec.minimum - 1e-8:
                dx, dy = u.x-target.x, u.y-target.y
                length = hypot(dx, dy)
                dx, dy = (dx/length, dy/length) if length else (1., 0.)
                reach = spec.minimum + 1
                x = max(.01, min(w.grid.width-.01, u.x+dx*reach))
                y = max(.01, min(w.grid.height-.01, u.y+dy*reach))
                travel(w, u, (x, y), 0., moves)
            else:
                _pursue(w, u, target, spec, them, previous, d, moves)
        return
    if u.aiming != target.id:
        u.aiming = target.id
        u.windup = w.tick + w.ticks(spec.windup)
    if w.tick >= max(u.ready, u.windup):
        if order.verb == "move":
            reactions.replies.pop(u.id)
        committed.append((u, target, spec, them))
    elif mobile and previous is not None:
        # No sliding through the actual wind-up. Tracking during reload is allowed.
        if not (systems and systems.timing and
                max(u.ready, u.windup) - w.tick <= w.ticks(spec.windup)):
            if reactions and previous != target.pos:
                reactions.pursuing(u)
            _pursue(w, u, target, spec, them, previous, d, moves)


def travel(w, u, dest, stop, moves, *, post=False, wall_reach=0.):
    """Plan movement, applying no state change to other units until the barrier."""
    spec = w.spec(u)
    routes = w.routes[u.owner]
    axis = w.players[u.owner].slot.facing
    facing = axis or 1
    # A point order on an x edge has to select the same local cell in both
    # frames, even before A* considers candidate paths.
    if not stop and axis and dest[0] == int(dest[0]) and dest[0] > 0:
        dest = (dest[0] + axis / (1 << 28), dest[1])
    if (post or u.order.verb == "assault") and not stop and not routes.allows(dest, spec.medium):
        # An attack-move denotes an area. Buildings may have appeared at the
        # ordered point since it was last scouted. Pure moves stay exact.
        nearby = routes.around(dest, 5, spec.medium, facing=facing)
        if nearby:
            dest = nearby[0]
    arrival = w.systems.arrival if w.systems and u.order.verb == "move" and not stop else None
    original = dest
    if arrival:
        dest = arrival.endpoint(w, u, spec, dest, routes, facing)
    distance = hypot(u.x-dest[0], u.y-dest[1])
    if distance <= stop + 1e-8 or (arrival and arrival.reached(w, u, spec, dest, routes, distance)):
        if arrival and original != dest:
            arrival.perimeter += 1
        if post:
            w.systems.posture.arrived(w, u)
        elif u.order.verb in ("move", "assault", "attack"):
            w.event("arrive", u.id, pos=u.pos)
            u.assign(Order(u.id, "guard" if u.order.verb == "assault" else "idle"))
        return
    if not spec.speed:
        return
    key = (dest[0], dest[1], stop, w.route_version(u.owner))
    if u.path_goal != key or not u.path:
        if u.path_goal == key and u.blocked:
            # Mobile units are not part of A*. Retest when a structure or
            # destination changes, not once per second on an identical grid.
            u.blocked += 1
            return
        u.blocked = 0
        u.path_goal = key
        ratio = max(0, 1 - stop/distance)
        end = (u.x + (dest[0]-u.x)*ratio, u.y + (dest[1]-u.y)*ratio)
        # The one-cell wall approach stops short of its actual work limit.
        # Preserve ordinary straight lines and all successful A* detours.
        if wall_reach:
            end = routes.approach_endpoint(u.pos, end, spec.medium)
        if routes.straight(u.pos, end, spec.medium):
            u.path = [end]
        else:
            u.path = routes.route(u.pos, dest, spec.medium, stop, facing)
            if not u.path and wall_reach:
                # A worker can stand near the square's corner even when
                # the usual stop circle misses every open tile interior.
                u.path = routes.route(u.pos, dest, spec.medium, wall_reach, facing, half_side=.5)
        if not u.path:
            if not u.blocked:
                w.event("blocked", u.id, pos=u.pos, destination=dest)
            u.blocked += 1
            return
    x, y = u.path[0]
    dx, dy = x-u.x, y-u.y
    length = hypot(dx, dy)
    if length <= spec.speed/w.hz + 1e-9:
        u.path.pop(0)
    else:
        ratio = spec.speed/(length*w.hz)
        x, y = _step_x(u.x, dx*ratio, axis, w.grid.width), u.y+dy*ratio
    if w.travel_grid(u.owner).straight(u.pos, (x, y), spec.medium):
        moves[u.id] = (x, y)
    else:
        u.path.clear()


def _sidestep(w, u, proposal, spec, facing):
    """Move across the intended line only when soft contact has canceled forward progress."""
    dx, dy = proposal[0] - u.x, proposal[1] - u.y
    d = hypot(dx, dy)
    if d < 1e-5:
        return None
    scale = min(spec.speed / w.hz, spec.radius, d) / d
    for sign in (facing, -facing):
        dest = (u.x - sign * dy * scale, u.y + sign * dx * scale)
        if w.travel_grid(u.owner).straight(u.pos, dest, spec.medium):
            return dest
    return None


def move(w, moves, *, sidestep=True):
    """Soft contact model. All steering is calculated against proposed positions."""
    if not moves:
        return
    api = accelerator()
    if api is None:
        changes = _steering(w, moves, sidestep)
    else:
        from .native.engine import steering
        changes = steering(api, w, moves, sidestep)
    carried = {}
    for u, x, y in changes:
        if hypot(x-u.x, y-u.y) > 1e-7:
            if getattr(w, "systems", None) and w.systems.incoming:
                w.systems.incoming.moved(w, u)
            if not u.started:
                w.event("start", u.id, pos=u.pos, verb=u.order.verb)
                u.started = True
        u.x, u.y, u.blocked = x, y, 0
        if u.capacity_used:
            carried[u.id] = (x, y)
    if carried:
        for passenger in w.units.values():
            if not passenger.inside:
                continue
            cur = passenger
            seen = {cur.id}
            while cur.inside:
                if cur.inside in carried:
                    passenger.x, passenger.y = carried[cur.inside]
                    break
                host = w.units.get(cur.inside)
                if host is None or host.id in seen:
                    break
                seen.add(host.id)
                cur = host


def _steering(w, moves, sidestep):
    cells = defaultdict(list)
    for u in w.units.values():
        s = w.spec(u)
        if not u.inside and not s.footprint:
            x, y = moves.get(u.id, u.pos)
            cells[int(x), int(y)].append((u.id, x, y, s.radius))
    changes = []
    for uid, (x, y) in moves.items():
        u = w.units[uid]
        s = w.spec(u)
        dx, dy = 0., 0.
        nearest = None
        for i in range(int(x)-1, int(x)+2):
            for j in range(int(y)-1, int(y)+2):
                for other, ox, oy, r in cells.get((i, j), ()):
                    if other == uid:
                        continue
                    dist = hypot(x-ox, y-oy)
                    if dist < r + s.radius:
                        if nearest is None or (dist, other) < nearest:
                            nearest = dist, other
                        # At sub-microtile separation, dividing by the distance
                        # can amplify mirrored route roundoff past our position
                        # grid. Resolve these contacts like coincident centers.
                        if dist < 1e-6:
                            axis = w.players[w.units[min(uid,other)].owner].slot.facing
                            pair = uid + other
                            angle = (pair & 0xffffffff if axis else pair) % 180
                            flip = 1 if uid < other else -1
                            nx, ny = flip*cos(angle)*(axis or 1), flip*sin(angle)
                        else:
                            nx, ny = (x-ox)/dist, (y-oy)/dist
                        dx += nx*(r+s.radius-dist)*.45
                        dy += ny*(r+s.radius-dist)*.45
        if dx or dy:
            length = hypot(x+dx-u.x, y+dy-u.y)
            k = min(1, s.speed / w.hz / max(length, 1e-8))
            alt = u.x + k*(x+dx-u.x), u.y + k*(y+dy-u.y)
            if w.travel_grid(u.owner).straight(u.pos, alt, s.medium):
                x, y = alt
        if sidestep and nearest and hypot(x-u.x, y-u.y) < 1e-6:
            # Pair orientation, shared even by opponents, yields opposite
            # displacements for head-on traffic and reflects with the layout.
            leader = w.units[min(uid, nearest[1])]
            frame = w.players[leader.owner].slot.facing or 1
            detour = _sidestep(w, u, moves[uid], s, frame)
            if detour:
                x, y = detour
                u.path.clear()
                u.path_goal = ()
                w.event("sidestep", uid, pos=u.pos, destination=detour)
        if w.players[u.owner].slot.facing:
            # Project only after integration. Exact binary fractions prevent many
            # small mirror roundoff errors from growing during soft collisions.
            q = 1 << 28
            zx, zy = round(x*q)/q, round(y*q)/q
            # A point on a vertical tile boundary cannot belong to the right
            # cell in both orientations. Resolve it in the seat's local frame.
            if zx.is_integer():
                zx += w.players[u.owner].slot.facing / q
            if w.travel_grid(u.owner).straight(u.pos, (zx,zy), s.medium):
                x,y = zx,zy
        changes.append((u, x, y))
    return changes


def resolve(w):
    bf = getattr(w, "battlefield", None)
    if bf is not None:
        try:
            from .battlefield import Battlefield
        except ModuleNotFoundError as exc:
            if exc.name == f"{__package__}.battlefield":
                bf = None
            else:
                raise
        else:
            if not isinstance(bf, Battlefield):
                bf = None
    kernel = settlement()
    if kernel is not None and kernel.resolve(w, bf):
        return
    due = defaultdict(list)  # target id -> [(hit, splash, marks)], resolved this tick only
    pending = []
    systems = getattr(w, "systems", None)
    missiles = systems.projectiles if systems else None
    if missiles:
        from .projectiles import Flight
    for shot in w.shots:
        if missiles and isinstance(shot, Flight):
            missiles.advance(w, shot, due, pending)
            continue
        if shot.due > w.tick:
            pending.append(shot)
            continue
        target = w.units.get(shot.target)
        missed = (not target or target.inside or not shot.damage or
                  (shot.radius >= 0 and hypot(target.x-shot.aim[0], target.y-shot.aim[1]) > shot.radius))
        if missed:
            w.event("miss", shot.source, target=shot.target, **marks(shot))
        else:
            due[target.id].append((shot, False, marks(shot)))
        if bf is not None:
            extras = bf.splash(w, shot, attacker=getattr(shot, "attacker", None))
            for extra in extras:
                due[extra.target].append((extra, True, marks(shot)))
            direct = not missed and shot.damage > 0
            bf.arrived(shot, shot.damage, "hit" if direct else "indirect" if extras else "miss")
    w.shots = pending
    fallen = []
    # Without area damage or moving missiles every hit is the fired target's own.
    # Keep that event log, and archives verified against it, byte for byte.
    classify = bool(bf is not None and bf.weapons
                    or missiles and (missiles.weapons or missiles.default))
    for key, hits in due.items():
        victim = w.units[key]
        for hit, splash, origin in hits:
            actual = min(victim.hp, hit.damage)
            victim.hp -= actual
            if actual and systems and systems.incoming and systems.incoming.threat_mode:
                systems.incoming.damage(w, hit, victim)
            w.event("damage", hit.source, target=key, damage=actual, weapon=hit.kind,
                    overkill=hit.damage-actual, hp=victim.hp,
                    **({"splash": splash} if classify else {}), **origin)
            if actual and victim.hp == 0:
                fallen.append((victim, hit.source))
    for victim, source in fallen:
        if victim.id in w.units:
            w.kill(victim, source)
