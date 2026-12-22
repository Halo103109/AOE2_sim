"""Bridge explicit DUC targets to real Orders with no authority over other seats."""
from __future__ import annotations

from math import dist

from .host_objects import Node, owner
from .language import ScriptError
from .targeting import tile


class Orders:
    facts = {"up-point-contains": 3}
    actions = {
        "up-target-objects": 4, "up-target-point": 4, "up-reset-building": 3,
        "up-reset-unit": 2, "up-get-point-contains": 4, "up-gather-inside": 4,
        "up-set-attack-stance": 3, "up-ungarrison": 2,
    }

    def contains(self, f, pos, code):
        for handle, obj in self.objects.items():
            if isinstance(obj, Node):
                if tile(obj.pos) == pos and (code == -1 or code in self.object_type(obj)):
                    return handle
                continue
            if not self.matches(f, obj, code):
                continue
            spec = self.bank.public_types[obj.kind]
            if tile(obj.pos) == pos or (spec.footprint and pos in self.grid.footprint(obj.pos, spec.footprint)):
                return handle
        return -1

    def cancel(self, f, u, keep_research=False):
        if not u.queue or (keep_research and u.queue[0] in self.bank.techs):
            return False
        if len(u.queue) > 1:
            f.approximate("cancel:front-only")
        # Reservation and refund amounts are reconciled from the next View.
        if self.bank.send(u, "cancel"):
            f.event("cancel", actor=self.handle(u))
            return True
        return False

    def target(self, f, u, target, point, action):
        b = self.bank
        spec = b.types[u.kind]
        if action == 18:
            return True
        if action == 5:
            if spec.footprint:
                return self.cancel(f, u)
            return b.send(u, "idle")
        if action == 9:
            return bool(u.capacity_used and self.grid.contains(point) and b.send(u, "unload", point=point))
        if action == 13:
            if u.capacity_used and spec.footprint:
                f.approximate("order:return-to-work")
                return b.send(u, "unload", point=u.pos)
            return False
        if target is not None:
            own = owner(target, self.view.owner) == self.view.owner
            if action == 0:
                if isinstance(target, Node):
                    resource = "food" if target.kind == "fish" else target.kind
                    return bool(resource in spec.gathers and b.send(u, "gather", target.id))
                if own and not target.finished and spec.gathers:
                    return b.send(u, "finish", target.id)
                if not own:
                    return self.scan.duc.attack(u, target)
            if action == 7:
                if not own or u.id == target.id:
                    return False
                room = b.types[target.kind].garrison or b.types[target.kind].transport
                return bool(room > target.capacity_used and b.send(u, "board", target.id))
            if action in (3, 4):
                f.approximate("order:follow-last-visible-position")
            point = target.pos
        if action in (0, 1, 2, 3, 4, 7, 19):
            if not self.grid.contains(point) or not spec.speed:
                return False
            if action == 2:
                f.approximate("order:patrol-outbound")
            return b.send(u, "assault" if action in (2, 19) else "move", point=point)
        raise ScriptError(f"unsupported direct action {action}")

    def command(self, f, op, a):
        by_object = op == "up-target-objects"
        action = f.num(a[1])
        actors = [self.objects[i] for i in self.entries[1]
                  if owner(self.objects[i], self.view.owner) == self.view.owner]
        remotes = [self.objects[k] for k in self.entries[2]]
        if action in (10, 21):
            if by_object:
                raise ScriptError("production requires a point command")
            tech = action == 21
            code = self.unit_code(f, a[2], a[3], tech=tech)
            for u in actors:
                self.request(f, "research" if tech else "train", code, actor=u.id)
            return
        if not actors or by_object and not remotes:
            self.bank.failures.append((op, str(action), "empty_selection"))
            return
        formation, stance = map(f.num, a[2:])
        point = None if by_object else self.point(f, a[0])
        for i, u in enumerate(actors):
            h = self.handle(u)
            if formation >= 0 or stance >= 0 or action == 2:
                f.approximate("order:posture-unmodeled")
                previous = self.poses.get(h, (-1, 0, 0))
                self.poses[h] = (previous[0] if formation < 0 else formation,
                                 previous[1] if stance < 0 else stance, int(action == 2))
            target = None
            if by_object:
                if len(remotes) > 1:
                    f.approximate("order:multiple-targets")
                target = (min(remotes, key=lambda t: dist(u.pos, t.pos))
                          if f.num(a[0]) else remotes[i % len(remotes)])
            ok = self.target(f, u, target, point, action)
            if not ok:
                self.bank.failures.append((op, str(action), "no_eligible_direct_order"))
            f.event("duc", actor=h, command=action, reserved=ok,
                    target=self.handle(target) if target else -1)

    def execute(self, f, op, a):
        if op in ("up-target-point", "up-target-objects"):
            self.command(f, op, a)
        elif op == "up-ungarrison":
            code = f.value(*a)
            for u in self.view.own:
                if u.capacity_used and self.matches(f, u, code):
                    self.bank.send(u, "unload", point=u.pos)
        elif op == "up-gather-inside":
            code, option = f.value(*a[:2]), f.value(*a[2:])
            if option:
                f.approximate("order:garrison-policy")
            self.mem.setdefault("inside", {})[code] = option
        elif op == "up-set-attack-stance":
            f.approximate("order:posture-unmodeled")
            for h in self.entries[1]:
                old = self.poses.get(h, (-1, 0, 0))
                self.poses[h] = old[0], f.value(*a[-2:]), old[2]
        elif op in ("up-reset-building", "up-reset-unit"):
            code = f.value(*a[-2:])
            for u in self.view.own:
                if not self.matches(f, u, code):
                    continue
                if op == "up-reset-building" and self.bank.types[u.kind].footprint:
                    self.cancel(f, u, bool(f.num(a[0])))
                elif op == "up-reset-unit" and not self.bank.types[u.kind].footprint:
                    self.bank.send(u, "idle")
        else:
            value = self.contains(f, self.point(f, a[0]), f.value(*a[-2:]))
            if op == "up-point-contains":
                return value >= 0
            f.put(f.key(a[1]), value)
        return True
