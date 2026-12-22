"""A public-view approach phase for explicit distant construction requests."""
from math import ceil, dist, floor


class Placement:
    def start_foundations(self, f):
        # Reservations only affect the PER spending window. The world charges
        # once, upon accepting the real build order. Keep physical stock separate.
        self.approaches = set()
        self.held_cost = [0]*4
        pending = self.mem.get("approaches", {})
        for uid, (name, site, goal, expires, escrow) in list(pending.items()):
            worker = self.own.get(uid)
            b = self.bank
            spec = b.types[name]
            del pending[uid]
            failure = None
            if worker is None or worker.inside or not worker.finished:
                failure = "builder_unavailable"
            elif worker.order.verb != "idle" and (worker.order.verb != "move" or worker.order.point != goal):
                failure = "builder_reassigned"
            elif f.ms >= expires:
                failure = "approach_expired"
            elif not b.affordable(spec) or not escrow and any(
                    v < c for v, c in zip(self.free(), spec.cost)):
                failure = "reservation_unavailable"
            elif self.buildable_tile(spec, site) is None:
                failure = "site_obstructed"
            elif dist(worker.pos, site) <= b.types[worker.kind].sight:
                b.ranked_sites[name] = worker, "build", site
                b.request("build", name)
                if escrow:
                    self.escrow[:] = [min(v, e) for v, e in zip(b.budget, self.escrow)]
                self.approaches.add(uid)
                f.event("arrived-at-site", actor=self.handle(worker), item=name)
            elif worker.order.verb == "move":
                self.hold_site(worker, spec, site, goal, expires, escrow)
            else:
                failure = "approach_interrupted"
            if failure:
                b.failures.append(("build", name, failure))
                f.event("release-site", item=name, reason=failure)
        if not pending:
            self.mem.pop("approaches", None)

    def hold_site(self, worker, spec, site, goal, expires, escrow):
        b = self.bank
        b.send(worker, "move", point=goal)
        self.approaches.add(worker.id)
        self.mem.setdefault("approaches", {})[worker.id] = (spec.name, site, goal, expires, escrow)
        self.occupied.update(self.grid.footprint(site, spec.footprint))
        b.items[spec.name] += 1
        b.pay(spec)
        self.held_cost = [v+c for v, c in zip(self.held_cost, spec.cost)]

    def approach_site(self, f, spec, point, escrow):
        b, grid = self.bank, self.bank.gov.grid
        site = self.buildable_tile(spec, point)
        if site is None or spec.medium != "land":
            return None
        cells = frozenset(grid.footprint(site, spec.footprint))
        workers = [u for u in b.workers if u.id not in b.sent and not u.inside and u.finished
                   and u.order.verb in ("idle", "gather", "guard")
                   and dist(u.pos, site) > b.types[u.kind].sight]
        for u in sorted(workers, key=lambda u: (bool(u.cargo), dist(u.pos, site), u.id)):
            unit = b.types[u.kind]
            if unit.speed <= 0 or unit.medium != "land":
                continue
            # Approach the near edge of the site on public terrain. Never
            # stand on the footprint or consult an unseen enemy obstruction.
            near = grid.around(site, unit.sight, unit.medium, cells, self.seat.facing)
            for goal in sorted(near, key=lambda p: dist(u.pos, p))[:8]:
                path = grid.route(u.pos, goal, unit.medium, 0, self.seat.facing)
                if not path:
                    continue
                length = sum(map(dist, [u.pos, *path[:-1]], path))
                expires = f.ms + ceil(1000*(10 + 2*length/unit.speed))
                f.approximate("manager:approach-building")
                self.hold_site(u, spec, site, goal, expires, escrow)
                f.event("approach-site", actor=self.handle(u), item=spec.name,
                        x=floor(site[0]), y=floor(site[1]))
                return u
        return None
