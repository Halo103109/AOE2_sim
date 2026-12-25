"""Opt-in livestock over existing harvest sites. No second food inventory.

The caller supplies speed and capture distance. Each matching, nonblocking
food site represents a single animal. Neutral and foreign animals require
normal sight, and movement uses the observer's known map plus physical checks.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import dist

from .rules import number


@dataclass(slots=True)
class Animal:
    keeper: int = 0
    live: bool = True
    destination: tuple | None = None
    path: tuple = ()


class Livestock:
    def __init__(self, config):
        if set(config) - {"speed", "capture_radius", "source"}:
            raise ValueError("unknown livestock option")
        self.source = config.get("source", "herd")
        if not isinstance(self.source, str) or not self.source:
            raise ValueError("expected an explicitly named harvest source")
        self.speed = number(config.get("speed"))
        self.radius = number(config.get("capture_radius"))
        if self.speed <= 0 or self.radius <= 0:
            raise ValueError("livestock requires a positive speed and capture radius")
        self.animals = {}

    def bind(self, w):
        if w.harvest is None:
            raise ValueError("livestock requires harvest")
        w.harvest.check(self.source, "food", "land")

    def check(self, kind, medium, farm, blocks, *, source=None, amount=None):
        if kind != "food" or medium != "land" or farm or blocks:
            raise ValueError("livestock needs a nonblocking land food source")

    def tracks(self, source):
        """Whether a new site of this harvest source is an animal of this module."""
        return source == self.source

    def register(self, uid, source, pos=None):
        self.animals[uid] = Animal()

    def reach(self, uid):
        """Capture distance, or None for an animal that nobody can own."""
        return self.radius

    def pace(self, uid):
        """Walking speed of one animal."""
        return self.speed

    def holds(self, uid):
        """Whether the animal still has to be killed before its food can be collected."""
        return False

    def ready_in(self, w, unit):
        """Ticks until a hunting unit strikes again, 0 if it is not between two strikes."""
        return 0

    def view(self, cls):
        """Observation schema of a seat, given the one for plain livestock."""
        return cls

    def fields(self, w, owner):
        """What this module adds to a seat's observation."""
        return {"livestock": self.public(w, owner)}

    def capture(self, w):
        """Keep a nearby owner. On an exact tie do not pick by slot number."""
        for uid, animal in self.animals.items():
            radius = self.reach(uid)
            if not animal.live or radius is None:
                continue
            node = w.nodes[uid]
            nearby = {}
            for unit in w.units.values():
                if unit.inside or unit.builders_needed or w.players[unit.owner].defeated:
                    continue
                distance = dist(unit.pos, node.pos)
                if distance <= radius and distance <= w.spec(unit).sight:
                    nearby[unit.owner] = min(distance, nearby.get(unit.owner, radius))
            old = animal.keeper
            if old in nearby:
                continue
            if nearby:
                best = min(nearby.values())
                winners = [p for p, d in nearby.items() if abs(d-best) < 1e-9]
                if len(winners) != 1:
                    continue
                new = winners[0]
            elif old and w.players[old].defeated:
                new = 0
            else:
                continue
            animal.keeper, animal.destination, animal.path = new, None, ()
            w._dirty = True
            w.event("livestock_control", uid, owner=new, previous=old)

    def public(self, w, owner):
        """Only expose current observations. Only the keeper sees the destination."""
        rows = []
        for i, (uid, entry) in enumerate(w.players[owner].resources.items(), 1):
            a = self.animals.get(uid)
            if a and self.reach(uid) is not None and entry[-1] == w.tick and entry[3] > 0:
                rows.append((-i, a.keeper, a.live, a.destination if owner == a.keeper else None))
        return tuple(rows)

    def command(self, w, player, order):
        handles = tuple(player.resources)
        if (player.defeated or type(order.actor) is not int
                or not -len(handles) <= order.actor < 0):
            return "unavailable"
        a = self.animals.get(handles[-order.actor-1])
        if not a or not a.live or a.keeper != player.slot.id:
            return "unavailable"
        if order.target or order.item or order.verb not in ("move", "idle"):
            return "invalid_livestock_order"
        if order.verb == "move":
            if not w.grid.contains(order.point):
                return "invalid_destination"
        elif order.point is not None:
            return "invalid_livestock_order"
        if a.destination != order.point:
            a.destination, a.path = order.point, ()
        return ""

    def work(self, w, unit, uid):
        """A worker present at the animal starts preparation. Harvest owns the ledger."""
        animal = self.animals.get(uid)
        if animal is None or not animal.live:
            return True
        if animal.keeper != unit.owner:
            return False
        animal.live, animal.keeper, animal.destination, animal.path = False, 0, None, ()
        w.event("livestock_preparation", uid, owner=unit.owner, worker=unit.id)
        return True

    def _move(self, w, node, animal):
        grid = w.routes[animal.keeper]
        physical = w.travel_grid(animal.keeper)
        end = animal.destination
        if not animal.path:
            if grid.allows(end, "land") and grid.straight(node.pos, end, "land"):
                animal.path = (end,)
            else:
                # Targets inside a known building end at a reachable edge.
                radius = 0 if grid.allows(end, "land") else 3
                facing = w.players[animal.keeper].slot.facing or 1
                animal.path = tuple(grid.route(node.pos, end, "land", radius, facing))
        self._walk(w, node, animal, physical, self.pace(node.id))

    @staticmethod
    def _walk(w, node, animal, physical, speed):
        """One tick along the planned path, never through a cell that is closed by now."""
        remaining = speed / w.hz
        while animal.path and remaining > 1e-10:
            step = animal.path[0]
            gap = dist(node.pos, step)
            point = step if gap <= remaining else tuple(
                x+(y-x)*(remaining/gap) for x, y in zip(node.pos, step))
            if not physical.allows(point, "land") or not physical.straight(node.pos, point, "land"):
                animal.path = ()
                break
            node.pos = point
            remaining -= gap
            if step == point:
                animal.path = animal.path[1:]
        if not animal.path:
            animal.destination = None

    def finish(self, w):
        self.capture(w)
        for uid, animal in self.animals.items():
            if animal.live and not w.nodes[uid].amount:
                animal.keeper, animal.live, animal.destination, animal.path = 0, False, None, ()
            if animal.destination is not None:
                self._move(w, w.nodes[uid], animal)
        self.capture(w)

    def state(self):
        return {"animals": [[uid, a.keeper, a.live, a.destination, a.path]
                            for uid, a in sorted(self.animals.items())]}

    def audit(self, w):
        for uid, a in self.animals.items():
            if (w.harvest.source(uid) != self.source or uid not in w.nodes or
                    (a.keeper and (a.keeper not in w.players or not a.live)) or
                    (a.destination is not None and not a.keeper) or
                    (a.live and not w.nodes[uid].amount)):
                raise AssertionError("invalid livestock state")
