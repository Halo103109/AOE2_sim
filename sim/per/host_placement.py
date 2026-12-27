"""A public-view approach phase for explicit distant construction requests."""
from collections import Counter
from copy import copy
from math import ceil, dist, floor

from .language import ScriptError


class Placement:
    def placement_data(self, f, op, a):
        f.approximate("manager:"+op)
        if op == "up-reset-placement":
            code = f.value(*a)
            # Only unresolved searches carry a failure history. Do not undo
            # orders already sent to a builder or charged by the world.
            for name in self.names_for(f, code):
                self.mem.get("zone_failures", {}).pop(name, None)
            return
        who, code = map(f.num, a[:2])
        players = self.players(f, who)
        owner = players[0] if len(players) == 1 and players[0] in self.view.allies else None
        self.mem["placement"] = (owner, code, f.value(*a[2:]))

    def placement_origin(self, f, owner, code):
        if owner is None or owner not in self.view.allies:
            return None
        local = owner == self.view.owner
        known = self.view.own if local else (*self.view.visible, *self.view.memory)
        refs = [u for u in known if u.owner == owner and u.finished] if not local else [
            u for u in known if u.finished and not u.inside]
        specific = [u for u in refs if code != -1 and self.matches(f, u, code)]
        choices = specific or [u for u in refs if u.kind == "town_center"]
        if not choices:
            return None
        return min(choices, key=lambda u: (dist(u.pos, self.seat.home), u.id)).pos

    def placement_center(self, f, mode, retries):
        if mode == 3:
            # The point is independent of the focus object and direction.
            return self.mem["point"]
        owner, code, distance = self.mem.get("placement", (self.view.owner, -1, 0))
        if mode == 1:
            owner, code = self.view.owner, -1
        origin = self.placement_origin(f, owner, code)
        if origin is None:
            return None
        target = self.focus(f, 249)
        known = [u for u in (*self.view.visible, *self.view.memory)
                 if u.owner not in self.view.allies and self.bank.public_types[u.kind].footprint
                 and (target is None or u.owner == target)]
        destination = self.center
        if known and (mode == 1 or not f.sn.get(270, 0)):
            destination = min(known, key=lambda u: (dist(origin, u.pos), u.id)).pos
        if mode == 1:
            return destination if known else None
        distance += retries * f.sn.get(269, 0)
        scale = dist(origin, destination)
        if not scale:
            return origin
        return tuple(start + (stop-start)*distance/scale for start, stop in zip(origin, destination))

    def zone_site(self, f, spec, mode):
        """Deterministic approximation. Search only when the script requests a build."""
        f.approximate("placement:managed-zone")
        failed = self.mem.setdefault("zone_failures", {})
        zone = min(max(f.sn.get(268, 20), 0), 2*max(self.extent))
        signature = (mode, zone, self.mem["point"] if mode == 3 else
                     self.mem.get("placement") if mode == 2 else None)
        last, n = failed.get(spec.name, (None, 0))
        retries = n if last == signature else 0
        center = self.placement_center(f, mode, retries)
        if center is None:
            return None
        # One unit of zone growth per seven unsuccessful re-requests. The
        # original internal pass clock is unavailable to the simulator.
        radius = min(zone//2 + retries//7, max(self.extent))
        b = self.bank
        danger = []
        for u in (*self.view.visible, *self.view.memory):
            if u.owner in self.view.allies or not u.finished:
                continue
            emitter = b.public_types[u.kind]
            if not emitter.footprint:
                continue
            if mode == 1:
                danger.append((u.pos, emitter.sight+2))
            elif emitter.attack and emitter.projectile:
                danger.append((u.pos, emitter.reach+0.5))
        x, y = map(floor, center)
        # Keep candidate generation inside the map even for a large offset.
        width, height = self.extent
        cells = ((i, j) for i in range(max(0, x-radius), min(width, x+radius+1))
                 for j in range(max(0, y-radius), min(height, y+radius+1)))
        for tile in sorted(cells, key=lambda p: (dist(p, center), p[0]*self.seat.facing, p[1])):
            point = self.buildable_tile(spec, tile)
            if point is None or any(dist(point, p) <= d for p, d in danger):
                continue
            failed.pop(spec.name, None)
            f.event("placement", mode=mode, item=spec.name, retries=retries, x=tile[0], y=tile[1])
            return point
        failed[spec.name] = signature, retries+1
        return None

    def set_builders(self, f, a):
        code, amount = f.value(*a[:2]), f.value(*a[2:])
        if not -1 <= amount <= 250:
            raise ScriptError(f"invalid assigned builder count {amount}")
        if code == 109:
            # Town centers require the distinct foundation type, 621.
            self.bank.failures.append(("up-assign-builders", "109", "requires_foundation_type"))
            return
        if code != 621:
            names = (self.catalog.objects[k] for k in self.catalog.object_ids(code))
            if not any(n in self.bank.types and self.bank.types[n].footprint for n in names):
                f.approximate("manager:unknown-builder-type")
                self.bank.failures.append(("up-assign-builders", str(code), "unknown_profile_item"))
                return
        self.mem.setdefault("builder_quota", {})[code] = amount
        f.event("builder-quota", code=code, amount=amount)

    def staff_foundations(self, f):
        """A minimum across all unfinished sites for a type, not per site."""
        self.builder_orders = set()
        quotas = self.mem.get("builder_quota")
        if not quotas:
            return
        b = self.bank
        groups = {}
        for site in self.view.own:
            if site.finished or not b.types[site.kind].footprint:
                continue
            if b.sent.get(site.id) and b.sent[site.id].verb == "cancel_build":
                continue
            code = self.catalog.ids.get(site.kind)
            group = self.catalog.classes.get(code)
            key = 621 if code == 109 else code
            if key not in quotas:
                key = group
            if key in quotas and quotas[key] >= 0:
                groups.setdefault(key, []).append(site)
        if not groups:
            return
        assigned = Counter()
        candidates = []
        protected = set()
        managed = self.mem.get("helper_orders", {})
        for worker in self.view.own:
            spec = b.types[worker.kind]
            if worker.inside or not worker.finished or not spec.gathers or spec.footprint:
                continue
            order = b.sent.get(worker.id) or worker.order
            if order.verb == "finish":
                assigned[order.target] += 1
            elif worker.id not in b.sent:
                if order.verb == "idle" or managed.get(worker.id) == order:
                    candidates.append(worker)
                elif order.verb in ("gather", "drop"):
                    protected.add(spec.medium)
        for key, sites in sorted(groups.items()):
            # A zero setting restores a one-worker minimum in this adapter.
            # A -1 disables extra allocations but does not cancel a first builder.
            deficit = max(1, quotas[key]) - sum(assigned[s.id] for s in sites)
            if deficit <= 0:
                continue
            # The setting itself is exact. Only the single-site, forced choice
            # of available idle builders has no manager-specific tie break.
            # For the other cases retain the old, explicitly tagged heuristic.
            site = sites[0]
            medium = ("water" if site.kind in b.gov.rules.supplies
                      and b.types[site.kind].medium == "water" else "land")
            eligible = [u for u in candidates if b.types[u.kind].medium == medium]
            if (quotas[key] == 0 or len(sites) > 1 or len(eligible) > deficit
                    or any(u.order.verb != "idle" or u.cargo for u in eligible)
                    or medium in protected or medium == "water"):
                f.approximate("manager:up-assign-builders")
            for _ in range(min(deficit, len(candidates))):
                pairs = []
                for s in sites:
                    water = s.kind in b.gov.rules.supplies and b.types[s.kind].medium == "water"
                    for worker in candidates:
                        spec = b.types[worker.kind]
                        if spec.medium != ("water" if water else "land"):
                            continue
                        if water and b.gov.rules.supplies[s.kind][0] not in spec.gathers:
                            continue
                        score = (assigned[s.id], worker.order.verb != "idle", bool(worker.cargo),
                                 dist(worker.pos, s.pos), s.id, worker.id)
                        pairs.append((score, worker, s))
                if not pairs:
                    break
                _, worker, site = min(pairs)
                if b.send(worker, "finish", site.id):
                    candidates.remove(worker)
                    assigned[site.id] += 1
                    self.builder_orders.add(worker.id)
                    f.event("builder", actor=self.handle(worker), target=self.handle(site))

    def start_foundations(self, f):
        # Reservations only affect the PER spending window. The world charges
        # once, upon accepting the real build order. Keep physical stock separate.
        self.approaches = set()
        self.held_cost = [0]*4
        pending = self.mem.get("approaches", {})
        stamps = self.mem.pop("approach_serials", {})
        watches = self.mem.pop("approach_watches", {})
        for key, retry in list(self.mem.get("deferred_sites", {}).items()):
            if f.ms >= retry[0] or self._explored(retry[1]):
                del self.mem["deferred_sites"][key]
        if not self.mem.get("deferred_sites"):
            self.mem.pop("deferred_sites", None)
        for uid, (name, site, goal, expires, escrow) in list(pending.items()):
            worker = self.own.get(uid)
            b = self.bank
            spec = b.types[name]
            del pending[uid]
            failure = None
            owned = uid in stamps and self._site_command(uid) == stamps[uid]
            watch = watches.get(uid)
            probing = bool(watch and watch[2])
            if worker is None or worker.inside or not worker.finished:
                failure = "builder_unavailable"
            elif uid in stamps and not owned:
                failure = "builder_reassigned"
            elif worker.order.verb != "idle" and (worker.order.verb != "move" or worker.order.point != goal):
                failure = "builder_reassigned"
            elif f.ms >= expires:
                failure = "approach_expired"
            elif not b.affordable(spec) or not escrow and any(
                    v < c for v, c in zip(self.free(), spec.cost)):
                failure = "reservation_unavailable"
            elif self.buildable_tile(spec, site) is None:
                failure = "site_obstructed"
            elif (dist(worker.pos, site) <= b.types[worker.kind].sight
                  and (unseen := self._unseen_footprint(spec, site))):
                route = self._survey_goal(worker, spec, site, unseen, goal) if owned else None
                if route is None:
                    failure = "approach_unreachable"
                else:
                    goal, _ = route
                    self.hold_site(worker, spec, site, goal, expires, escrow)
                    f.event("survey-site", actor=self.handle(worker), item=name)
            elif dist(worker.pos, site) <= b.types[worker.kind].sight:
                b.ranked_sites[name] = worker, "build", site
                b.request("build", name)
                self.book_purchase(uid, spec, escrow)
                self.approaches.add(uid)
                self.scheduled_cells.update(self.grid.footprint(site, spec.dimensions))
                f.event("arrived-at-site", actor=self.handle(worker), item=name)
            elif probing and not self._within_deadline(worker, site, expires - f.ms):
                failure = "approach_too_far"
            elif worker.order.verb == "move" or (owned and probing):
                if owned:
                    grid = self._approach_grid()
                    # A move into fog may be accepted without moving at all.
                    # Use only our own position and receipt, never World routes.
                    stuck = (watch is not None and watch[0] == worker.pos
                             and self.view.tick - watch[1] >= 3*self.view.hz)
                    if stuck or worker.order.verb == "idle" or not grid.allows(goal, b.types[worker.kind].medium):
                        step = self._restage(grid, worker, spec, site, probing or stuck)
                        if step is None or (stuck and step[0] == goal):
                            failure = "approach_unreachable"
                        elif step[1] is not None and dist(step[0], site) > min(watch[3], dist(worker.pos, site)) + 1:
                            # Allow a one-tile sidestep. Do not successively
                            # extend that allowance on an unknown coastline.
                            failure = "approach_diverging"
                            best = min(watch[3], dist(worker.pos, site))
                            deferred = self.mem.setdefault("deferred_sites", {})
                            deferred[name, site] = (expires, step[1], self._unseen_footprint(spec, site), best)
                            if len(deferred) > 32:
                                del deferred[min(deferred, key=lambda k: (deferred[k][0], k))]
                        else:
                            goal, frontier = step
                            probing = frontier is not None
                            f.event("reroute-site", actor=self.handle(worker), item=name)
                if not failure:
                    self.hold_site(worker, spec, site, goal, expires, escrow, watch=watch, probing=probing)
            else:
                failure = "approach_interrupted"
            if failure:
                # A canceled reservation must not strand the builder on a dead move.
                # An intervening order (even to the same point) belongs to its issuer.
                if (owned and worker and not worker.inside and worker.finished
                        and worker.order.verb == "move" and worker.order.point == goal):
                    b.send(worker, "idle")
                b.failures.append(("build", name, failure))
                f.event("release-site", item=name, reason=failure)
        if not pending:
            self.mem.pop("approaches", None)

    def hold_site(self, worker, spec, site, goal, expires, escrow, *, watch=None, probing=False):
        b = self.bank
        b.send(worker, "move", point=goal)
        if getattr(self.grid, "explored", None):
            serial = self._site_command(worker.id)
            if b.sent[worker.id] is not None:
                serial = serial[0]+1, self.view.tick
            self.mem.setdefault("approach_serials", {})[worker.id] = serial
            if probing or not self._explored(goal):
                if not watch or worker.pos != watch[0] or b.sent[worker.id] is not None:
                    nearest = dist(worker.pos, site)
                    if watch and watch[2]:
                        nearest = min(nearest, watch[3])
                    watch = worker.pos, self.view.tick, probing, nearest
                self.mem.setdefault("approach_watches", {})[worker.id] = watch
        self.approaches.add(worker.id)
        self.mem.setdefault("approaches", {})[worker.id] = (spec.name, site, goal, expires, escrow)
        self.occupied.update(self.grid.footprint(site, spec.dimensions))
        self.scheduled_cells.update(self.grid.footprint(site, spec.dimensions))
        b.items[spec.name] += 1
        b.pay(spec)
        self.held_cost = [v+c for v, c in zip(self.held_cost, spec.cost)]

    def _site_command(self, uid):
        return next(((count, tick) for actor, count, tick in self.view.commands if actor == uid), (0, 0))

    def _approach_grid(self):
        if not getattr(self.grid, "explored", None):
            return self.bank.gov.grid
        # Use the same remembered blockers as PER path queries. Temporary
        # reservations must not leak into later queries or reveal the referee.
        routes = self._public_routes()
        grid = copy(routes.grid)
        grid.walkable = routes.gates  # a previous query may have opened its own endpoints
        grid.solid = grid.solid | self.bank.gov.grid.solid
        return grid

    def _unseen_footprint(self, spec, site):
        """Unknown tile centres of a legal fixed-map land site, in the seat's view."""
        seen = getattr(self.grid, "explored", None)
        if not seen or spec.medium != "land":
            return ()
        return tuple((x+.5, y+.5) for x, y in self.grid.footprint(site, spec.dimensions)
                     if seen[y][x] != "1")

    def _survey_goal(self, worker, spec, site, unseen, current=None):
        # Seeing the centre is not enough. Take a short step on known ground
        # with sight of at least one additional cell. Large lots may need more
        # than one such step. Do not replace a site or extend its reservation.
        grid = self._approach_grid()
        unit = self.bank.types[worker.kind]
        seen = self.grid.explored
        cells = frozenset(grid.footprint(site, spec.dimensions))
        near = grid.around(site, unit.sight, unit.medium, cells, self.seat.facing)
        options = []
        for goal in near:
            d = dist(worker.pos, goal)
            if not 0 < d <= unit.sight or seen[floor(goal[1])][floor(goal[0])] != "1":
                continue
            reveal = sum(dist(goal, p) <= unit.sight for p in unseen)
            if reveal:
                options.append((goal, reveal, d))
        # If the existing move will reveal a missing cell, let it finish.
        options.sort(key=lambda row: (row[0] != current, -row[1], row[2]))
        for goal, _, _ in options[:8]:
            path = grid.route(worker.pos, goal, unit.medium, 0, self.seat.facing)
            if path and all(seen[floor(y)][floor(x)] == "1" for x, y in path):
                return goal, path
        return None

    def _stage(self, grid, worker, spec, site):
        unit = self.bank.types[worker.kind]
        cells = frozenset(grid.footprint(site, spec.dimensions))
        near = grid.around(site, unit.sight, unit.medium, cells, self.seat.facing)
        for goal in sorted(near, key=lambda p: dist(worker.pos, p))[:8]:
            path = grid.route(worker.pos, goal, unit.medium, 0, self.seat.facing)
            if path:
                return goal, path
        return None

    def _within_deadline(self, worker, site, remaining_ms):
        # Stop a coastal detour once even a straight walk at the current
        # speed cannot bring the requested site into sight before expiry.
        unit = self.bank.types[worker.kind]
        return dist(worker.pos, site) <= unit.sight + unit.speed*remaining_ms/1000

    def _explored(self, point):
        x, y = map(floor, point)
        return self.grid.explored[y][x] == "1"

    def _restage(self, grid, worker, spec, site, probing):
        route = self._stage(grid, worker, spec, site)
        if route is None:
            return None
        goal, path = route
        if not probing:
            return goal, None
        # A distant scout can have seen the far bank without a crossing.
        # A fully explored route needs no probing. Otherwise take at most
        # one local sight radius along its explored prefix before replanning.
        frontier = next((p for p in path if not self._explored(p)), None)
        if frontier is None:
            return goal, None
        unit = self.bank.types[worker.kind]
        last = None
        for point in path:
            if not self._explored(point) or dist(worker.pos, point) > unit.sight:
                break
            last = point
        if last is None:
            return None
        return last, frontier

    def approach_site(self, f, spec, point, escrow, *, check=False):
        b = self.bank
        site = self.buildable_tile(spec, point)
        if site is None or spec.medium != "land":
            return None
        unseen = self._unseen_footprint(spec, site)
        workers = [u for u in b.workers if u.id not in b.sent and not u.inside and u.finished
                   and u.order.verb in ("idle", "gather", "guard")
                   and (unseen or dist(u.pos, site) > b.types[u.kind].sight)]
        # A script may repeat the same request every scan. After a detour
        # fails, defer that site until the original deadline or new evidence
        # (the first unseen route cell, the lot or a closer worker). No escrow.
        retry = self.mem.get("deferred_sites", {}).get((spec.name, site))
        if workers and retry and unseen == retry[2]:
            workers = [u for u in workers if dist(u.pos, site) + 1 < retry[3]]
            if not workers and not check:
                f.approximate("manager:defer-building")
                f.event("defer-site", item=spec.name, x=floor(site[0]), y=floor(site[1]))
        if not workers:
            return None
        grid = self._approach_grid()
        for u in sorted(workers, key=lambda u: (bool(u.cargo), dist(u.pos, site), u.id)):
            unit = b.types[u.kind]
            if unit.speed <= 0 or unit.medium != "land":
                continue
            route = (self._survey_goal(u, spec, site, unseen) if dist(u.pos, site) <= unit.sight
                     else self._stage(grid, u, spec, site))
            if route is None:
                continue
            if check:
                return u
            goal, path = route
            length = sum(map(dist, [u.pos, *path[:-1]], path))
            expires = f.ms + ceil(1000*(10 + 2*length/unit.speed))
            f.approximate("manager:approach-building")
            self.hold_site(u, spec, site, goal, expires, escrow)
            f.event("approach-site", actor=self.handle(u), item=spec.name,
                    x=floor(site[0]), y=floor(site[1]))
            return u
        return None
