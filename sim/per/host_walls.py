"""Optional PER perimeter placement using public terrain and owned structures."""
from __future__ import annotations

from functools import lru_cache
from math import dist, floor

from .language import ScriptError


SEGMENTS = frozenset((72, 117, 155))
GATES = frozenset((487, 792))


@lru_cache(maxsize=128)
def perimeter(cx, cy, layer, width, height):
    """Immutable octagon in terrain coordinates. Clip at the map boundary."""
    radius = {1: 12, 2: 22}[layer]
    ring = set()
    for y in range(-radius, radius):
        span = min(radius, radius*3//2 - max(-y, y+1))
        for x in range(-span, span):
            if x not in (-span, span-1) and y not in (-radius, radius-1):
                continue
            i, j = cx+x, cy+y
            if 0 <= i < width and 0 <= j < height:
                ring.add((i, j))
    return frozenset(ring)


class Walls:
    def ring(self, layer):
        if layer not in (1, 2):
            raise ScriptError("wall perimeter must be 1 or 2")
        x, y = self.seat.home
        # Tie breaks are local to the seat, including the central half-tile.
        cx = floor(x + (.5 if self.seat.facing >= 0 else 0))
        return perimeter(cx, floor(y+.5), layer, self.grid.width, self.grid.height)

    def prepare_walls(self):
        self.walled = "fortifications" in getattr(self.view, "modules", ())
        self.barriers = {}
        self.gate_slots = set()
        self.scheduled_cells = set()
        if not self.walled:
            return
        initial = self.mem.get("initial_walls")
        for u in self.view.own:
            code = self.catalog.ids.get(u.kind)
            if code not in SEGMENTS and code not in GATES:
                continue
            for tile in self.grid.footprint(u.pos, self.bank.types[u.kind].dimensions):
                self.barriers[tile] = u
                if u.finished and initial is not None and u.id not in initial and code in SEGMENTS:
                    self.gate_slots.add(tile)
        if initial is None:
            self.mem["initial_walls"] = frozenset(u.id for u in self.barriers.values())
        for layer in self.mem.get("perimeters", {}):
            self.reserve_layer(layer)

    def reserve_layer(self, layer):
        reserved = self.bank.wall_clearance
        for x, y in self.ring(layer):
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    reserved.add((x+dx, y+dy))
        self.bank.ranked_sites.clear()

    def enable_layer(self, f, layer):
        self.ring(layer)  # validate before committing metadata
        if not self.walled:
            f.approximate("manager:enable-wall-placement")
            self.mem.setdefault("settings", {})["enable-wall-placement", ()] = layer
            return
        f.approximate("walls:octagon")
        layers = self.mem.setdefault("perimeters", {})
        if layer not in layers:
            layers[layer] = self.view.tick
            self.reserve_layer(layer)

    def progress_layer(self, f, layer):
        ring = self.ring(layer)
        enabled = self.mem.get("perimeters", {}).get(layer)
        if not self.walled:
            f.approximate("walls:no-perimeter-service")
            return 0
        if enabled is None or enabled >= self.view.tick or not ring:
            return 0
        f.approximate("walls:octagon")
        # Only public terrain, known wood sites, and own completed structures.
        closed = {cell for cell, u in self.barriers.items() if u.finished}
        closed.update((floor(x), floor(y)) for _, k, (x, y), n, *_ in self.view.resources
                      if n and k == "wood")
        closed.update((x, y) for x, y in ring if self.grid.rows[y][x] in "~#")
        return 100*len(ring.intersection(closed))//len(ring)

    def gate_sites(self, spec, ring):
        width, height = spec.dimensions
        slots = self.gate_slots & ring
        for x, y in slots:
            point = (x+width/2, y+height/2)
            cells = self.grid.footprint(point, spec.dimensions)
            if all(cell in slots for cell in cells):
                yield point

    def wall_order(self, f, op, a):
        check = op.startswith("can-")
        gate = op.endswith("-gate")
        layer = f.num(a[0])
        ring = self.ring(layer)
        b = self.bank
        if not self.walled:
            f.approximate("walls:no-perimeter-service")
            if not check:
                b.failures.append((op, str(layer), "no_perimeter_service"))
            return False
        f.approximate("walls:octagon")
        code = (792 if f.sn.get(304, 0) == 1 else 487) if gate else f.num(a[1])
        if not gate and code not in SEGMENTS and code != -399:
            raise ScriptError("unexpected wall type")
        name = self.item_name(f, code)
        spec = b.types.get(name)
        reason = "wall_placement_disabled"
        if layer in self.mem.get("perimeters", {}):
            reason = "no_eligible_site_or_budget"
            if (spec and b.affordable(spec) and all(n <= v for n, v in zip(spec.cost, self.free()))):
                sites = self.gate_sites(spec, ring) if gate else ((x+.5, y+.5) for x, y in ring)
                if self.place_wall(f, spec, sites, check):
                    return True
        if not check:
            b.failures.append((op, name or str(code), reason))
        return False

    def place_wall(self, f, spec, sites, check):
        b = self.bank
        workers = [u for u in b.workers if u.finished and not u.inside and u.id not in b.sent
                   and u.order.verb in ("idle", "gather", "guard")]
        if not workers:
            return False
        def score(p):
            return min(dist(u.pos, p) for u in workers), p[1], p[0]*self.seat.facing
        for point in sorted(sites, key=score):
            site = self.buildable_tile(spec, point)
            if site is None:
                continue
            near = [u for u in workers if dist(u.pos, site) <= b.types[u.kind].sight]
            if near:
                builder = b.builder([u for u in near if not u.cargo] or near, site)
                if not check:
                    b.ranked_sites[spec.name] = builder, "build", site
                    b.request("build", spec.name)
                    self.book_purchase(builder.id, spec, False)
                    self.scheduled_cells.update(self.grid.footprint(site, spec.dimensions))
            else:
                builder = self.approach_site(f, spec, site, False, check=check)
                if not builder:
                    continue
            if not check:
                f.event("wall-order", actor=self.handle(builder), item=spec.name)
            return True
        return False
