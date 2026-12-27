"""Bridge explicit DUC targets to real Orders with no authority over other seats."""
from __future__ import annotations

from copy import copy
from math import dist

from ..model import Order
from ..posture import eligible
from ..rules import producers
from .host_catalog import RES
from .host_objects import NODE_CODES, Node, owner
from .language import ScriptError
from .targeting import tile


class Orders:
    facts = {"up-point-contains": 3}
    actions = {
        "up-target-objects": 4, "up-target-point": 4, "up-reset-building": 3,
        "up-reset-unit": 2, "up-get-point-contains": 4, "up-gather-inside": 4,
        "up-set-attack-stance": 3, "up-ungarrison": 2, "up-drop-resources": 3,
        "delete-building": 1, "delete-unit": 1, "up-delete-objects": 4,
        "up-delete-distant-farms": 2, "resign": 0,
    }

    def contains(self, f, pos, code):
        # Tree and mine ids are defined by resource nodes. Do not attempt
        # to resolve them as trainable units while walking the same tile.
        resource_only = (not self.catalog.object_ids(code) and
                         (code in NODE_CODES or any(900+row["class_id"] == code
                                                    for row in self.catalog.resources.values())))
        # Test coverage before type: only an object on this tile may resolve
        # the code, so an unknown id is reported there and nowhere else.
        for handle, obj in self.objects.items():
            if isinstance(obj, Node):
                if tile(obj.pos) != pos:
                    continue
                if code == -1 or code in self.object_type(obj):
                    return handle
                if not resource_only:
                    # An unresolved id cannot be ruled out on an occupied tile.
                    self.names_for(f, code)
                continue
            if resource_only:
                continue
            spec = self.bank.public_types[obj.kind]
            if spec.footprint:
                # Bounds of Grid.footprint, without listing its cells.
                width, height = spec.dimensions
                covers = (0 <= pos[0] - obj.pos[0] + width/2 < width and
                          0 <= pos[1] - obj.pos[1] + height/2 < height)
            else:
                covers = tile(obj.pos) == pos
            if covers and self.matches(f, obj, code):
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

    def remove(self, f, u):
        if u.inside:
            return False
        if u.finished:
            return self.bank.send(u, "retire")
        if "construction" not in getattr(self.view, "modules", ()):
            f.approximate("manager:foundation-cancel-unavailable")
            return False
        return self.bank.send(u, "cancel_build")

    def remove_matching(self, f, op, a):
        if op == "up-delete-distant-farms":
            limit = f.value(*a)
            depots = [d.pos for d in self.view.own if d.finished and
                      "food" in self.bank.types[d.kind].accepts and
                      self.bank.types[d.kind].medium == "land"]
            f.approximate("farm:depot-distance")
            for u in self.view.own:
                if u.kind == "farm" and depots and min(dist(u.pos, d) for d in depots) > limit:
                    self.remove(f, u)
            return
        many = op == "up-delete-objects"
        code = f.value(*a[:2]) if many else f.num(a[0])
        if not many and code not in self.catalog.objects:
            f.approximate(f"delete:unsupported-type:{code}")
            return
        threshold = f.value(*a[2:]) if many else None
        for u in self.view.own:
            if not self.matches(f, u, code):
                continue
            if many:
                if u.hp >= threshold:
                    continue
            elif bool(self.bank.types[u.kind].footprint) != (op == "delete-building"):
                continue
            if self.remove(f, u) and not many:
                break

    def request_drop(self, f, a):
        resource, minimum = f.num(a[0]), f.value(*a[1:])
        if resource not in (*range(4), 905, 907, 909, 910, 933, 949, 958):
            raise ScriptError(f"unsupported drop resource {resource}")
        for u in self.view.own:
            if u.inside or not u.cargo or u.cargo < minimum or not self.bank.types[u.kind].gathers:
                continue
            if resource in range(4):
                if u.cargo_kind != RES[resource]:
                    continue
            else:
                if u.cargo_kind != "food":
                    continue
                site = self.supply.get(u.order.target) if u.order.verb == "gather" else None
                if site is None or site.source in ("", "hunt"):
                    f.approximate("cargo:uncertain-source")
                if site is None or not site.resource(resource):
                    continue
            if self.bank.send(u, "drop"):
                f.event("request-drop", actor=self.handle(u), amount=u.cargo)

    def after_release(self, f, carrier, ids):
        """Use only the active same-scan setting and the specific departing passengers.

        The release is already first in the seat's command buffer. Each work
        order has its own receipt. A blocked exit leaves its worker inside,
        so World rejects the following instruction rather than teleporting.
        """
        rally = self.rally_updates.get(carrier.id)
        if not rally or rally.point is None or not self.bank.types[carrier.kind].footprint:
            return
        target = self.rally_targets.get(carrier.id)
        if target is carrier:
            return
        f.approximate("order:passenger-rally-task")
        for uid in ids:
            u = self.own[uid]
            if uid in self.bank.sent or u.inside != carrier.id:
                continue
            if isinstance(target, Node):
                # Ordinary right-click semantics include resource compatibility.
                self.target(f, u, target, None, 0)
            elif target is not None and getattr(target, "resource_id", 0) and target.finished:
                if self.bank.types[u.kind].gathers:
                    self.field_job(u, target.resource_id)
            elif target is None and self.bank.types[u.kind].speed:
                self.bank.send(u, "move", point=rally.point)

    def field_job(self, u, rid):
        # PER sees the building. The world harvests its single-worker supply.
        b = self.bank
        spec = b.types[u.kind]
        node = b.known.get(rid)
        if (not node or node[3] <= 0 or node[5] != self.view.tick
                or node[1] not in spec.gathers or spec.medium != node[4]):
            return False
        if rid in b.claims and not (u.order.verb == "gather" and u.order.target == rid):
            return False
        if any(o and o.verb == "gather" and o.target == rid for o in b.sent.values()):
            return False
        return b.send(u, "gather", rid)

    @staticmethod
    def accept_point_moves(memory, tick, orders, accepted, executed):
        """Only a real receipt can transfer a move to the forest watcher."""
        proposed = memory.pop("point_pending", None)
        if not proposed or proposed[0] != tick:
            return
        for order, ok, serial in zip(orders, accepted, executed, strict=True):
            if not (ok and serial and order.verb == "move"):
                continue
            if proposal := proposed[1].get(order.actor):
                command, pos = proposal
                if order is command:
                    memory.setdefault("point_moves", {})[order.actor] = (order.point, serial, pos, tick, pos)

    def _forest_detour(self, u, goal, start):
        """Bound a short exploration task only while the target remains unknown.

        A worker running along the outside of a forest can keep moving but
        never reach the next few tiles. Both tests are on the seat's map.
        A known target, long trip, obstacle other than trees or a clear
        approach from either point leaves the original command in control.
        """
        sight = self.bank.types[u.kind].sight
        gap = dist(start, goal)
        if not self.grid.forest or gap > 2 * sight or dist(u.pos, goal) <= gap + sight:
            return False
        x, y = tile(goal)
        if self.grid.explored[y][x] == "1":
            return False
        routes = self._public_routes()
        grid = copy(routes.grid)
        grid.walkable = routes.gates
        if grid.straight(start, goal, "land") or grid.straight(u.pos, goal, "land"):
            return False
        grid.set_forest(())
        return grid.straight(start, goal, "land") and grid.straight(u.pos, goal, "land")

    def reconsider_point_moves(self, f):
        """A blind point may turn out to be in or behind observed trees.

        Check stagnation or a diverging short trip on the public grid.
        Preserve new orders. Never infer harvesting from movement.
        """
        watch = self.mem.get("point_moves")
        if not watch:
            return
        serials = {uid: (n, tick) for uid, n, tick in self.view.commands}
        tick = self.view.tick
        reserved = (self.approaches | self.scout_orders | self.retreat_orders | self.builder_orders
                    | self.group_orders.keys() | self.reaction_orders.keys())
        for uid, (point, serial, pos, since, start) in list(watch.items()):
            u = self.own.get(uid)
            if (u is None or not u.finished or u.inside or uid in reserved
                    or serials.get(uid) != serial or u.order.verb != "move" or u.order.point != point):
                del watch[uid]
                continue
            if u.pos != pos:
                watch[uid] = (point, serial, u.pos, tick, start)
                if (uid not in self.bank.sent and not u.cargo and tick - serial[1] >= 3 * self.view.hz
                        and self._forest_detour(u, self._canonical_dest(point), start)):
                    f.approximate("order:fixed-forest-detour")
                    self.bank.send(u, "idle")
                    del watch[uid]
                continue
            if tick - since < 3 * self.view.hz or uid in self.bank.sent:
                continue
            # Bound the cost even if other units are temporarily occupying the path.
            watch[uid] = (point, serial, pos, tick, start)
            if not self.grid.forest:
                continue
            dest = self._canonical_dest(point)
            if tile(dest) in self.grid.forest:
                goal = self._tree_edge(u, point)
            else:
                routes = self._public_routes()
                grid = copy(routes.grid)
                grid.walkable = routes.gates
                facing = self.seat.facing
                if grid.straight(pos, dest, "land") or grid.route(pos, dest, "land", 0, facing):
                    continue
                # Release a cut-off destination only if the same observed
                # grid would permit the trip without the forest layer.
                grid.set_forest(())
                if not (grid.straight(pos, dest, "land") or grid.route(pos, dest, "land", 0, facing)):
                    continue
                goal = None
            f.approximate("order:fixed-tree-stall")
            if goal is not None and dist(goal, pos) > 1e-6:
                self.bank.send(u, "move", point=goal)
            else:
                self.bank.send(u, "idle")
            del watch[uid]
        if not watch:
            self.mem.pop("point_moves", None)

    def _tree_edge(self, u, point):
        # An explicit point move is not a resource order. Only the seat's
        # own observed terrain and blockers can supply a walkable endpoint.
        routes = self._public_routes()
        grid = copy(routes.grid)
        grid.walkable = routes.gates  # queries may have opened their destinations
        x, y = tile(self._canonical_dest(point))
        center = x+.5, y+.5
        facing = self.seat.facing
        # Some coordinates are several cells inside a forest. Approach only
        # close enough to inspect this cell, using this worker's own sight.
        radius = self.bank.types[u.kind].sight
        near = grid.around(center, radius, "land", facing=facing)
        for goal in sorted(near, key=lambda p: (dist(center, p), dist(u.pos, p))):
            a, b = tile(goal)
            if self.grid.explored[b][a] != "1":
                continue
            if grid.straight(u.pos, goal, "land") or grid.route(u.pos, goal, "land", 0, facing):
                return goal
        return None

    def target(self, f, u, target, point, action):
        b = self.bank
        if isinstance(u, Node):
            if not u.live or u.owner != self.view.owner:
                return False
            if action == 5:
                return b.send(u, "idle")
            if target is not None:
                point = target.pos
            if action in (0, 1, 3, 4) and self.grid.contains(point):
                if action in (3, 4):
                    f.approximate("order:follow-last-visible-position")
                return b.send(u, "move", point=point)
            return False
        spec = b.types[u.kind]
        if action == 18:
            return True
        if action == 5:
            if spec.footprint:
                return self.cancel(f, u)
            return b.send(u, "idle")
        if action == 8:
            return self.remove(f, u)
        if action == 9:
            if not u.capacity_used or not self.grid.contains(point):
                return False
            # A distant building exit is directional. Keep the actual spawn
            # inside the world's unload radius. Never project a transport.
            if spec.footprint and not spec.transport and (d := dist(u.pos, point)) > 2:
                f.approximate("order:building-unload-direction")
                point = tuple(x+(y-x)*1.75/d for x, y in zip(u.pos, point))
            return b.send(u, "unload", point=point)
        if action == 11:
            if "construction" not in getattr(self.view, "modules", ()):
                f.approximate("manager:rally-unavailable")
                return False
            if not spec.footprint or not u.finished:
                return False
            if not any(not s.footprint and s.name not in b.disabled
                       and u.kind in producers(s, b.aliases) for s in b.types.values()):
                return False
            resource = 0
            if target is not None:
                # Preserve an explicit public tree handle. A click on the
                # same ground coordinates is still a point-only setting.
                if (getattr(self.grid, "wood_rally", False)
                        and u.kind == "town_center" and isinstance(target, Node) and target.kind == "wood"):
                    resource = target.id
                    f.approximate("order:fixed-tree-rally")
                else:
                    f.approximate("order:rally-object-position")
                point = target.pos
            if point == (-1, -1) and not f.sn.get(292, 0):
                point = None
            if point is not None and not self.grid.contains(point):
                return False
            if not self.independent_rally:
                return b.send(u, "rally", resource, point=point)
            # A producer can change its rally point and still train or
            # release an occupant. The last setting survives this scan.
            self.rally_updates[u.id] = Order(u.id, "rally", resource, point)
            self.rally_targets[u.id] = target
            return True
        if action == 13:
            if u.capacity_used and spec.footprint:
                if "shelter" in getattr(self.view, "modules", ()):
                    return b.send(u, "return_work")
                f.approximate("order:return-to-work")
                return b.send(u, "unload", point=u.pos)
            return False
        if target is not None:
            own = owner(target, self.view.owner) == self.view.owner
            if action == 0:
                if isinstance(target, Node):
                    if target.live and not own:
                        return False
                    resource = "food" if target.kind == "fish" else target.kind
                    return bool(resource in spec.gathers and b.send(u, "gather", target.id))
                if own and not target.finished and spec.gathers:
                    return b.send(u, "finish", target.id)
                if own and spec.gathers and target.resource_id:
                    return not u.inside and self.field_job(u, target.resource_id)
                if not own:
                    return self.scan.duc.attack(u, target)
            if action == 7:
                if isinstance(target, Node) or not own or u.id == target.id:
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
                if self.posture:
                    if not eligible(spec):
                        return False
                    return (b.sent.get(u.id) == Order(u.id, "patrol", point=point)
                            or b.send(u, "patrol", point=point))
                f.approximate("order:patrol-outbound")
            fixed = (action == 1 and target is None and spec.gathers and spec.medium == "land"
                     and getattr(self.grid, "explored", None))
            if fixed:
                x, y = tile(self._canonical_dest(point))
            if fixed and (x, y) in self.grid.forest:
                f.approximate("order:fixed-tree-edge")
                point = self._tree_edge(u, point)
                if point is None:
                    return False
            verb = "assault" if action in (2, 19) else "move"
            if self.posture and b.sent.get(u.id) == Order(u.id, verb, point=point):
                return True
            sent = b.send(u, verb, point=point)
            if (sent and fixed and b.sent.get(u.id) is not None and self.allow_approximate
                    and self.grid.explored[y][x] != "1"):
                pending = self.mem.setdefault("point_pending", (self.view.tick, {}))
                pending[1][u.id] = (b.sent[u.id], u.pos)
            return sent
        raise ScriptError(f"unsupported direct action {action}")

    def set_stance(self, u, stance):
        if stance not in range(4):
            raise ScriptError(f"unsupported attack stance {stance}")
        if (not isinstance(u, Node) and u.id in self.own and u.finished and not u.inside
                and eligible(self.bank.types[u.kind])):
            self.stance_updates[u.id] = Order(u.id, "stance", stance)

    def command(self, f, op, a):
        by_object = op == "up-target-objects"
        action = f.num(a[1])
        actors = [self.objects[i] for i in self.entries[1]
                  if owner(self.objects[i], self.view.owner) == self.view.owner]
        remotes = [self.objects[k] for k in self.entries[2]]
        if action == 14 and not by_object:
            # One command per carrier. Selecting every passenger permits an
            # ordinary unload. A partial selection may never eject extra units.
            selected = {}
            for u in actors:
                if getattr(u, "inside", 0) in self.own:
                    selected.setdefault(u.inside, []).append(u.id)
            if not selected:
                self.bank.failures.append((op, str(action), "no_selected_passengers"))
            for actor, ids in selected.items():
                # Search lists may repeat an ID. A duplicate selection must
                # never turn into permission to empty the building.
                ids = tuple(dict.fromkeys(ids))
                carrier = self.own[actor]
                passenger = 0 if len(ids) == carrier.capacity_used else ids[0]
                if passenger and len(ids) > 1:
                    f.approximate("order:one-passenger-per-carrier")
                    self.bank.failures.append((op, str(action), "partial_unload_selection"))
                if not self.bank.send(carrier, "unload", passenger):
                    self.bank.failures.append((op, str(action), "carrier_already_reserved"))
                else:
                    self.after_release(f, carrier, (passenger,) if passenger else ids)
                    f.event("ungarrison", actor=self.handle(carrier), count=1 if passenger else len(ids))
            return
        if action in (10, 21):
            if by_object:
                raise ScriptError("production requires a point command")
            tech = action == 21
            code = self.unit_code(f, a[2], a[3], tech=tech)
            for u in actors:
                self.request(f, "research" if tech else "train", code, actor=u.id)
            return
        if self.posture and action == 18:
            # Stance/formation only. No destination or remote is needed.
            by_object = False
        if by_object and f.num(a[0]) == 1:
            # Option one uses the current target, even if the remote list
            # contains other objects. A stale selection never falls back.
            remotes = [self.selected] if self.selected is not None else []
        if not actors or by_object and not remotes:
            self.bank.failures.append((op, str(action), "empty_selection"))
            return
        formation, stance = map(f.num, a[2:])
        point = None
        if not by_object:
            if action == 11 and f.num(a[0]) == -1:
                # The documented reset uses coordinates (-1, -1). Some DE
                # scripts supply a literal -1 instead of a goal pair.
                f.approximate("order:rally-negative-index")
            elif action not in (5, 8, 13, 18):
                point = self.destination(f, a[0])
        for i, u in enumerate(actors):
            h = self.handle(u)
            if self.posture:
                if stance != -1:
                    self.set_stance(u, stance)
                if formation >= 0:
                    f.approximate("order:formation-unmodeled")
                    self.poses[h] = (formation, 0, 0)
            elif formation >= 0 or stance >= 0 or action == 2:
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
        elif op == "up-drop-resources":
            self.request_drop(f, a)
        elif op in ("delete-building", "delete-unit", "up-delete-objects", "up-delete-distant-farms"):
            self.remove_matching(f, op, a)
        elif op == "resign":
            if "endgame" not in getattr(self.view, "modules", ()):
                raise ScriptError("resignation requires the endgame system")
            carrier = next((u for u in self.view.own if not u.inside and u.id not in self.bank.sent), None)
            if carrier is None:
                self.bank.failures.append((op, "", "no_available_actor"))
            else:
                self.bank.send(carrier, "resign")
        elif op == "up-ungarrison":
            code = f.value(*a)
            for u in self.view.own:
                if u.capacity_used and self.matches(f, u, code):
                    self.bank.send(u, "unload", point=u.pos)
        elif op == "up-gather-inside":
            code, option = f.value(*a[:2]), f.value(*a[2:])
            self.mem.setdefault("inside", {})[code] = option
            if "shelter" in getattr(self.view, "modules", ()) and option in (-1, 0, 1):
                # Only existing, completed, own buildings. Last setting wins
                # within a single PER scan, independently of production.
                for u in self.view.own:
                    if u.finished and self.bank.types[u.kind].footprint and self.matches(f, u, code):
                        self.hold_updates[u.id] = Order(u.id, "hold_inside", option)
            elif option:
                f.approximate("order:garrison-policy")
        elif op == "up-set-attack-stance":
            stance = f.value(*a[-2:])
            if self.posture:
                code = f.num(a[0])
                for u in self.view.own:
                    if self.matches(f, u, code):
                        self.set_stance(u, stance)
            else:
                f.approximate("order:posture-unmodeled")
                for h in self.entries[1]:
                    old = self.poses.get(h, (-1, 0, 0))
                    self.poses[h] = old[0], stance, old[2]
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
