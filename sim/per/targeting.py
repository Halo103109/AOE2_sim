"""Seat-local direct unit control. No referee IDs for attacks or resources."""
from __future__ import annotations

from math import ceil, dist, floor

from ..combat import can_target


def tile(pos):
    return tuple(floor(x) for x in pos)


class Targeting:
    """Transient DUC registers for one pass; object identity is never persisted into fog."""

    def __init__(self, scan):
        self.scan = scan
        self.view = scan.view
        self.frame = scan.frame
        self.seat = scan.seat
        self.center = self.seat.home
        self.clear()

    def clear(self):
        self.entries = {"local": [], "remote": []}
        self.last = {"local": 0, "remote": 0}
        self.cursor = {}
        self.selected = None
        self.radius = (-1, -1)

    def sight(self, pos):
        if not self.seat.grid.contains(pos):
            return False
        return any(tile(c.pos) == pos for c in self.view.visible) or any(
            u.finished and not u.inside and dist(pos, u.pos) <= self.frame.types[u.kind].sight
            for u in self.view.own
        )

    def search(self, side, token, limit):
        name = self.scan.names[token]
        focus = self.view.owner if side == "local" else self.scan.player("focus-player")
        units = self.view.own if focus == self.view.owner else (c for c in self.view.visible if c.owner == focus)
        query = (focus, name)
        previous, offset = self.cursor.get(side, (None, 0))
        if previous != query:
            offset = 0
        available = [u for u in units if u.finished and u.kind == name and not getattr(u, "inside", 0)]
        selected = self.entries[side]
        count = 0
        while offset < len(available) and count < limit and len(selected) < 240:
            u = available[offset]
            offset += 1
            if self.radius != (-1, -1):
                lo, hi = self.radius
                distance = dist(self.center, u.pos)
                if distance < lo or (hi >= 0 and distance > hi):
                    continue
            selected.append(u)
            count += 1
        self.last[side] = count
        self.cursor[side] = query, offset

    def attribute(self, u, i, field):
        if field == "index":
            return i
        if field == "distance":
            return dist(self.center, u.pos)
        if field == "hp":
            return u.hp
        if field == "activity":
            working = u.order.verb == "finish" if hasattr(u, "order") else u.id in self.view.building_workers
            return 602 if working else -1
        raise AssertionError(field)

    def point(self, base):
        return self.scan.goals.get(base, 0), self.scan.goals.get(base + 1, 0)

    def write(self, base, point):
        self.scan.write(base, point[0])
        self.scan.write(base + 1, point[1])

    def attack(self, actor, target):
        # A local number can coincide with an enemy handle. Require a live Contact.
        if (target is None or not hasattr(target, "owner") or target.owner in self.view.allies
                or not self.frame.types[actor.kind].attack
                or not can_target(self.frame.types[actor.kind], self.frame.public_types[target.kind])):
            return False
        return self.frame.send(actor, "attack", target.id)

    def now(self):
        target = self.scan.player("target-player")
        opponents = self.scan.active.difference(self.view.allies)
        if target is None and not self.scan.strategic.get("sn-target-player-number"):
            target = min(opponents, key=lambda p: (dist(self.seat.starts[p], self.seat.home), p), default=None)
        if target not in opponents:
            self.frame.failures.append(("attack-now", "", "no_active_opponent"))
            return
        troops = [u for u in self.frame.land + self.frame.ships if u.id not in self.frame.sent]
        sn = self.scan.strategic
        percentage = max(0, min(100, sn.get("sn-percent-attack-soldiers", 100)))
        size = max(0, sn.get("sn-maximum-attack-group-size", len(troops)))
        groups = max(0, sn.get("sn-number-attack-groups", 1))
        limit = min(size * groups, ceil(len(troops) * percentage / 100))
        if limit < max(1, sn.get("sn-minimum-attack-group-size", 1)):
            self.frame.failures.append(("attack-now", "", "insufficient_group"))
            return
        for actor in troops[:limit]:
            spec = self.frame.types[actor.kind]
            visible = [c for c in self.view.visible if c.owner == target
                       and can_target(spec, self.frame.public_types[c.kind])]
            if visible:
                self.attack(actor, min(visible, key=lambda c: (dist(c.pos, actor.pos), c.id)))
            else:
                point = self.seat.starts[target]
                if not self.seat.grid.allows(point, spec.medium):
                    points = self.seat.grid.around(point, 10, spec.medium, facing=self.seat.facing)
                    if not points:
                        self.frame.failures.append(("attack-now", actor.kind, "no_public_approach"))
                        continue
                    point = points[0]
                self.frame.send(actor, "assault", point=point)

    def command(self, op, a):
        if op == "attack-now":
            self.now()
        elif op == "up-full-reset-search":
            self.clear()
        elif op == "up-reset-search":
            for side, i in (("local", 0), ("remote", 2)):
                if a[i]:
                    self.cursor.pop(side, None)
                if a[i+1]:
                    self.entries[side].clear()
                    self.last[side] = 0
        elif op == "up-reset-filters":
            self.radius = (-1, -1)
            self.cursor.clear()
        elif op in ("up-find-local", "up-find-remote"):
            self.search(op.rsplit("-", 1)[1], a[1], a[3])
        elif op == "up-get-search-state":
            for side, base in (("local", a[0]), ("remote", a[0] + 2)):
                self.write(base, (len(self.entries[side]), self.last[side]))
        elif op == "up-set-target-object":
            rows = self.entries[a[0]]
            self.selected = rows[a[2]] if a[2] < len(rows) else None
            if self.selected is None:
                self.frame.failures.append((op, a[0], "invalid_index"))
        elif op == "up-get-point":
            pos = self.seat.home if a[0] == "self" else self.selected.pos if self.selected else (-1, -1)
            self.write(a[1], tile(pos))
        elif op == "up-get-point-distance":
            self.scan.write(a[2], floor(dist(self.point(a[0]), self.point(a[1]))))
        elif op == "up-lerp-tiles":
            x, y = self.point(a[0]), self.point(a[1])
            ratio = a[3] / max(dist(x, y), 1e-12)
            self.write(a[0], tuple(round(v + ratio * (w - v)) for v, w in zip(x, y)))
        elif op == "up-bound-point":
            x, y = self.point(a[1])
            self.write(a[0], (min(max(0, x), self.seat.grid.width - 1), min(max(0, y), self.seat.grid.height - 1)))
        elif op == "up-set-target-point":
            self.center = self.point(a[0])
        elif op == "up-filter-distance":
            self.radius = a[1], a[3]
        elif op == "up-clean-search":
            self.entries[a[0]].sort(key=lambda u: self.attribute(u, 0, a[1]), reverse=a[2] == "descending")
        elif op == "up-remove-objects":
            self.entries[a[0]] = [u for i, u in enumerate(self.entries[a[0]])
                                  if not self.scan.compare(self.attribute(u, i, a[1]), a[2])]
        elif op == "up-target-point":
            point = self.point(a[0]) if a[1] != "idle" else None
            if point is not None and not self.seat.grid.contains(point):
                self.frame.failures.append((op, "", "outside_map"))
                return
            if not self.entries["local"]:
                self.frame.failures.append((op, "", "no_local_actor"))
            for actor in self.entries["local"]:
                if not self.frame.types[actor.kind].speed or not self.frame.send(actor, a[1], point=point):
                    self.frame.failures.append((op, actor.kind, "ineligible_or_busy"))
        elif op == "up-target-objects":
            targets = self.entries["remote"]
            if a[0]:
                targets = [self.selected] if self.selected else []
            if not targets:
                self.frame.failures.append((op, "", "no_current_target"))
                return
            if not self.entries["local"]:
                self.frame.failures.append((op, "", "no_local_actor"))
            for i, actor in enumerate(self.entries["local"]):
                if not self.attack(actor, targets[i % len(targets)]):
                    self.frame.failures.append((op, actor.kind, "ineligible_or_busy"))
        else:
            raise AssertionError(f"unhandled action {op}")
