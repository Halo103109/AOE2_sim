"""What each unit really did in the last tick, for display only.

An order says what a unit was told. The page must not turn it into work, so this module
listens to one ``World.step`` like ``weapons.explosions`` does and keeps one small row per
unit: the executed deed, a heading and the last shot. It changes no argument, result, event,
random stream or plan, and nothing in the engine or in a controller reads it.

``rows`` adds these optional keys to a seat's OWN units, never to a contact:

``act``     the deed of the last tick, or why there was none. See ``ACTS``.
``face``    heading 0..7, clockwise on the map from east. Absent until something is known.
            Kept with the track of every tick, so it never depends on which frames were seen.
``on``      unit type or resource kind that ``act`` refers to, only if the seat knows it.
``struck``  tick of the last executed shot or blow, while it is still recent.
``aimIn``   ticks until the weapon is ready, while ``act`` is ``aim``.

Everything here comes from the unit's own seat, so both the referee and that seat may see
the same row. The heading of an enemy can point at something hidden and is not reported.
"""
from __future__ import annotations

from contextlib import contextmanager
from math import atan2, hypot, pi
import re

from ..combat import separation
from ..economy import _can_build

WORK = ("chop", "mine", "farm", "forage", "hunt", "fish", "gather", "build", "repair", "heal")
STILL = ("idle", "wait", "aim", "reload")
SITE = ("foundation", "renewing", "produce")
ACTS = (*WORK, "strike", "unload", "walk", "return", *STILL, *SITE)

_KEEP = pi / 8 + .14     # a heading changes only when it clearly leaves its eighth
_STEP = .15              # part of a full step below which a shove is not a walk
_FOOD = (("fish", r"fish"), ("farm", r"farm|field"), ("forage", r"berr|forage|bush"),
         ("hunt", r"herd|hunt|deer|boar|sheep|game"))


def heading(dx, dy, old=None):
    """Nearest of eight directions. Keeps ``old`` near a border, so jitter does not flicker."""
    if not hypot(dx, dy) > 1e-6:
        return old
    angle = atan2(dy, dx)
    if old is not None and abs((angle - old * pi / 4 + pi) % (2 * pi) - pi) <= _KEEP:
        return old
    return round(angle / (pi / 4)) % 8


def _harvesting(w, node):
    """Name the work by the resource, and food by its configured source. Never guess one."""
    if node.kind != "food":
        return {"wood": "chop", "gold": "mine", "stone": "mine"}.get(node.kind, "gather")
    if node.medium == "water":
        return "fish"
    if node.farm:
        return "farm"
    name = (w.harvest.source(node.id) if w.harvest is not None else None) or ""
    return next((act for act, words in _FOOD if re.search(words, name.lower())), "gather")


@contextmanager
def _around(target, name, make):
    """Replace one method of one object while the step runs."""
    if target is None:
        yield
        return
    original = getattr(target, name)
    setattr(target, name, make(original))
    try:
        yield
    finally:
        delattr(target, name)


@contextmanager
def witness(world, tracks):
    """Update ``tracks`` (unit id -> row) with what the enclosed ``World.step`` executes."""
    w, deeds = world, {}

    def did(uid, act, pos=None, on=None):
        deeds[uid] = act, pos, on

    def event(original):
        def listen(kind, actor, **data):
            if kind == "hunt_strike":
                did(actor, "hunt", data["pos"], "food")
            if kind == "fire":
                target = w.units.get(data["target"])
                did(actor, "strike", data["aim"], target.kind if target else None)
            elif kind in ("heal", "delivery"):
                target = w.units[data["target"]]
                did(actor, "heal" if kind == "heal" else "unload", target.pos, target.kind)
            return original(kind, actor, **data)
        return listen

    def contribute(original):
        def listen(world, worker, host):
            result = original(world, worker, host)
            if w.construction.working(world, worker, host):
                did(worker.id, "build", host.pos, host.kind)
            return result
        return listen

    def mend(original):
        def listen(world, u, moves):
            host = w.units.get(u.order.target)
            before = host.hp if host else 0
            result = original(world, u, moves)
            if host and host.hp > before:
                did(u.id, "repair", host.pos, host.kind)
            return result
        return listen

    def harvest(original):
        def listen(world, u, node, base, **options):
            entry = w.harvest._nodes.get(node.id)
            left = entry.prep_left if entry else 0
            result = original(world, u, node, base, **options)
            if result or entry and entry.prep_left != left:
                did(u.id, _harvesting(w, node), node.pos, node.kind)
            return result
        return listen

    crews = _crews(w) if w.construction is None else {}
    before = {u.id: (u.pos, u.inside, u.work, u.cargo, bool(u.queue and u.queue[0].ticks),
                     u.order) for u in w.units.values()}
    with (_around(w, "event", event), _around(w.construction, "contribute", contribute),
          _around(w.construction, "plan", mend), _around(w.harvest, "work", harvest)):
        yield
    for site, (needed, crew) in crews.items():
        host = w.units.get(site)
        done = needed - host.builders_needed if host else 0
        # Everyone in reach worked, or the first ones finished the site. Otherwise nobody is named.
        if done == len(crew) or host and not host.builders_needed and 0 < done < len(crew):
            for uid in crew[:done]:
                did(uid, "build", host.pos, host.kind)
    fresh = {}
    for u in w.units.values():
        old = tracks.get(u.id, {})
        row = fresh[u.id] = {k: old[k] for k in ("face", "struck") if k in old}
        start = before.get(u.id)
        if u.inside or start is None or start[1]:
            continue  # carried or just set down: that is no step of its own
        (x, y), _, work, cargo, busy, order = start
        spec = w.players[u.owner].types[u.kind]
        if spec.footprint:
            act, _, on = deeds.get(u.id, (None, None, None))
            if act == "strike":
                row.update(act=act, struck=w.tick)
                if on:
                    row["on"] = on
            elif busy and not u.builders_needed:
                row["act"] = "produce"
            continue
        dx, dy = u.x - x, u.y - y
        moved = hypot(dx, dy) >= max(1e-6, _STEP * spec.speed / w.hz)
        act, pos, on = deeds.get(u.id, (None, None, None))
        if act is None and not moved:
            act, pos, on = _plain(w, u, order, work, cargo)
        if act:
            row["act"] = act
            if on:
                row["on"] = on
            if act == "strike":
                row["struck"] = w.tick
            dx, dy = pos[0] - u.x, pos[1] - u.y
        elif moved:
            row["act"] = "return" if u.cargo and (u.returning or u.order.verb == "drop") else "walk"
        elif u.aiming and u.last_target:
            # Where this unit itself last saw its target. Keep it: the order can end before the shot.
            dx, dy = u.last_target[0] - u.x, u.last_target[1] - u.y
        else:
            continue
        face = heading(dx, dy, row.get("face"))
        if face is not None:
            row["face"] = face
    tracks.clear()
    tracks.update(fresh)


def _crews(w):
    """``{site: (work left, builders in reach)}`` before a step without the construction module.

    That engine path keeps no record of who worked. Every builder that passes these checks, the
    same ones as in ``economy.plan``, takes one tick off the site, in the order of ``w.units``.
    """
    result = {}
    for u in w.units.values():
        if u.order.verb != "finish" or u.inside or u.builders_needed or w.players[u.owner].defeated:
            continue
        host = w.units.get(u.order.target)
        if (host and host.builders_needed and host.owner == u.owner and _can_build(w, u, w.spec(host), host)
                and separation(u, host, w.spec(u), w.spec(host)) <= .9):
            result.setdefault(host.id, (host.builders_needed, []))[1].append(u.id)
    return result


def _plain(w, u, order, work, cargo):
    """The same facts for a site without a harvest source."""
    if order.verb == "gather" and (u.work > work or u.cargo > cargo):
        node = w.nodes.get(order.target)
        if node:
            return _harvesting(w, node), node.pos, node.kind
    return None, None, None


def carry_over(tracks, old, new):
    """After an intervention: forget moved units. Another order on the spot keeps the heading."""
    result = {}
    for uid, row in tracks.items():
        a, b = old.units.get(uid), new.units.get(uid)
        if a is None or b is None:
            continue
        if a.pos != b.pos:
            row = {}
        elif a.order != b.order:
            row = {k: row[k] for k in ("face",) if k in row}
        result[uid] = row
    return result


def rows(world, tracks, owner):
    """``{Own.id: display keys}`` for one seat, from that seat's own knowledge."""
    w, p = world, world.players[owner]
    return {u.id: _row(w, p, u, tracks.get(u.id, {}))
            for u in w.units.values() if u.owner == owner and not u.inside}


def _row(w, p, u, track):
    out = {k: track[k] for k in ("act", "face", "on") if k in track}
    if "struck" in track and 0 <= w.tick - track["struck"] <= w.hz:
        out["struck"] = track["struck"]
    if u.builders_needed:
        out["act"] = "renewing" if u.renewing else "foundation"
        return out
    if "act" not in out:
        # Nothing was executed: tell a unit without a task from one that is held up.
        out["act"] = "wait" if u.queue or u.order.verb not in ("idle", "guard") else "idle"
        if w.livestock and u.order.verb == "gather" and w.livestock.ready_in(w, u):
            out.update(act="reload", on="food")     # between two strikes at a living animal
    if out["act"] in ("idle", "wait"):
        foe = w.units.get(u.aiming) if u.aiming in p.visible else None
        if foe is not None and not foe.inside:
            wait = max(u.ready, u.windup) - w.tick
            out.update(act="aim" if 0 < wait <= w.ticks(p.types[u.kind].windup) else "reload", on=foe.kind)
            if out["act"] == "aim":
                out["aimIn"] = int(wait)
    if out["act"] == "wait" and "struck" in out:
        out["act"] = "reload"  # it has just attacked, even if that target is gone by now
    if "on" not in out and (kind := _destination(w, p, u)):
        out["on"] = kind
    return out


def _destination(w, p, u):
    """What the unit is heading for, if its own seat can name it."""
    verb, key = u.order.verb, u.order.target
    if verb == "gather":
        known = p.resources.get(key)
        return known[1] if known and not (u.cargo and u.returning) else None
    if verb in ("finish", "repair", "board"):
        host = w.units.get(key)
        return host.kind if host and host.owner == u.owner else None
    key = key if verb == "attack" else u.focus
    foe = w.units.get(key) if key in p.visible else None
    return foe.kind if foe and not foe.inside else None
