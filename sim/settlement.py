"""Replaceable example macro policy. Only reads the public map and its seat's View."""
from __future__ import annotations

from collections import Counter, defaultdict
from math import dist, floor, hypot
from .harvest import Harvest
from .map import Grid, CARDINAL
from .model import Order
from .progression import plan_step, progression_enabled
from .reach import Reach, settings as access_settings
from .rules import RESOURCES, integer, prerequisites, producers as production_sites

try:
    from .native.ai import current_ai, python_path
except ModuleNotFoundError as exc:
    # A reduced Python-only distribution may omit the optional package.
    if exc.name != __package__ + ".native":
        raise

    def current_ai():
        return None

    def python_path(reason):
        pass


def _detect_shore(terrain, terrain_kind, home):
    if terrain_kind == "open":
        return None
    if terrain_kind == "islands":
        start = max(1, floor(home[1]) + 1)
        below = next((i for i in range(start, len(terrain)) if set(terrain[i]) == {"~"}), None)
        if below is not None:
            return below
    first = next((i for i, row in enumerate(terrain) if "~" in row), None)
    if first is None or first == 0:
        return None
    if terrain_kind == "coast" or all(set(row) == {"~"} for row in terrain[first:]):
        return first
    return None


def _harvest_config(book):
    systems = book.get("systems")
    if systems is None:
        return {}, {}
    if not isinstance(systems, dict):
        raise ValueError("expected systems settings")
    if "harvest" not in systems:
        return {}, {}
    harvest = Harvest.from_settings(systems["harvest"])
    return dict(harvest.sources), dict(harvest.farm_sources)


def _site_fallback(economy, rules):
    """Optional wider placement search: ``(extra, min_age, types)``, or ``None`` if unset."""
    if "site_fallback" not in economy:
        return None
    raw = economy["site_fallback"]
    if type(raw) is not dict or set(raw) != {"extra", "min_age", "types"}:
        raise ValueError("site_fallback expects exactly extra, min_age and types")
    extra, min_age = integer(raw["extra"], 1), integer(raw["min_age"], 1)
    if min_age > 4:
        raise ValueError("site_fallback min_age must be within 1..4")
    names = raw["types"]
    if type(names) is not list or not names or any(type(n) is not str for n in names):
        raise ValueError("site_fallback types must be a non-empty list of names")
    if len(set(names)) != len(names):
        raise ValueError("duplicate site_fallback types")
    # Names a civilization replaces or disables stay valid: one book may serve several seats.
    if bad := [n for n in names if n not in rules.types or not rules.types[n].footprint]:
        raise ValueError(f"site_fallback types are not buildings: {bad}")
    return extra, min_age, tuple(names)


def _gather_capacity(spec, unit_spec, role, kind, medium, *, civ="", techs=()):
    """Estimate carry capacity for ``role`` on a node, or ``None`` if disallowed."""
    if kind not in unit_spec.gathers:
        return None
    if spec is None:
        return unit_spec.capacity if medium == unit_spec.medium else None
    if kind not in spec.kinds or medium != spec.medium:
        return None
    if spec.gatherers is not None:
        if role not in spec.gatherers:
            return None
    elif medium != unit_spec.medium:
        return None
    return spec.capacity_for(role, unit_spec.capacity, civ=civ, techs=techs)


class Governor:
    # Loaded workers this policy took off a stalled trip to reopen a drop-off.
    carriers = frozenset()
    # Memory of sites that workers could not walk to. None until the first observation.
    attempts = gather_access = None
    receipts = False    # whether the host passes them on, see sim.reach

    def __init__(self, terrain, rules, book, name, home, opponents, cap, facing=1):
        self.facing = facing
        self.grid = Grid(terrain)
        self.rules, self.book, self.name = rules, book, name
        self.home, self.opponents, self.cap = home, tuple(opponents), cap
        self.config = book["plans"][name]
        economy = book.get("economy", {})
        if not isinstance(economy, dict):
            raise ValueError("expected economy settings")
        self.limits = {
            "land": integer(economy.get("workers_per_site", 8), 1),
            "water": integer(economy.get("fishers_per_site", 3), 1),
        }
        self.woodcutters = integer(economy.get("recovery_woodcutters", 3), 1)
        self.siege_reserve = economy.get("siege_reserve", False)
        if type(self.siege_reserve) is not bool:
            raise ValueError("expected boolean siege_reserve")
        self.siege_site_extra = integer(economy.get("siege_site_extra", 0))
        self.site_fallback = _site_fallback(economy, rules)
        self.gather_access = access_settings(economy)
        terrain_kind = book.get("terrain_kind")
        if terrain_kind is not None and (
            type(terrain_kind) is not str or terrain_kind not in ("open", "coast", "islands")
        ):
            raise ValueError("invalid terrain_kind")
        self.terrain_kind = terrain_kind
        self.shore = _detect_shore(terrain, terrain_kind, home)
        siting = book.get("siting", {})
        flags = ("remember_structures", "avoid_fire", "avoid_harvest_fire",
                 "clear_exits", "survey_building")
        if (not isinstance(siting, dict)
                or set(siting) - set(flags) - {"mobile_memory_s", "retry_s"}
                or any(type(siting.get(k, False)) is not bool for k in flags)):
            raise ValueError("invalid siting settings")
        for key in flags:
            setattr(self, key, siting.get(key, False))
        self.mobile_memory_s = integer(siting.get("mobile_memory_s", 0))
        self.retry_s = integer(siting.get("retry_s", 0))
        self.harvest_sources, self.farm_sources = _harvest_config(book)
        self.placements = {}
        self._seat_key = None
        self._profile = None

    def __call__(self, view):
        # The policy sees its own intents and the next View, never referee receipts.
        # A missing foundation might equally mean it was destroyed before observation.
        if self.retry_s:
            installed = {(u.kind, u.pos) for u in view.own if self.rules.types[u.kind].footprint}
            self.placements[view.owner] = {
                key: tick for key, tick in self.placements.get(view.owner, {}).items()
                if key not in installed and 0 <= view.tick - tick < self.retry_s * view.hz
            }
        decisions = Decisions(self, view)
        orders = decisions.orders()
        decisions.commit(self)
        if self.retry_s:
            for order in orders:
                if order.verb == "build":
                    self.placements[view.owner][order.item, order.point] = view.tick
        return orders


class Decisions:
    """Single-observation budget. One action per actor, and no free items."""

    def __init__(self, gov, view):
        self.gov, self.view = gov, view
        self.plan, self.book = gov.config, gov.book
        self.opts = self.book["tactics"]
        key = (view.civ, view.techs)
        if key != gov._seat_key or not hasattr(gov, "_progression_enabled"):
            gov._profile = gov.rules.profile(*key)
            gov._seat_key = key
            gov._progression_enabled = progression_enabled(gov.rules, self.book, view.civ)
        self.types, self.techs, _, self.supplies, self.aliases, self.disabled = gov._profile
        self.use_progression = gov._progression_enabled
        if self.use_progression:
            (
                self.progression,
                self.age_target,
                self.age_ready_to_save,
                gov._progression_cache,
            ) = plan_step(
                view,
                gov.rules,
                self.book,
                gov.name,
                naval=bool(gov.shore),
                profile=gov._profile,
                cache=getattr(gov, "_progression_cache", None),
            )
        else:
            self.progression = ()
            self.age_target = None
            self.age_ready_to_save = False
        self.age = min(view.age, len(self.book["labor"])) - 1
        self.budget = list(view.stock)
        self.by_type = defaultdict(list)
        self.complete = set(view.techs)
        self.used = view.pop
        self.items = Counter()
        self.sent = {}
        self.enemies = [v for v in view.visible if v.owner not in view.allies]
        self.defenses = [
            (u.pos, self.types[u.kind]) for u in (*view.visible, *view.memory)
            if u.owner not in view.allies and self.types[u.kind].footprint
            and self.types[u.kind].attack and self.types[u.kind].reach >= 1
        ] if gov.avoid_fire or gov.avoid_harvest_fire or gov.clear_exits else []
        self.land = []
        self.ships = []
        self.pending_land = 0
        self.nodes = defaultdict(list)
        self.known = {n[0]: n for n in view.resources}
        self.fields = {u.resource_id: u for u in view.own if u.resource_id}
        self.claims = {u.order.target for u in view.own if u.order.verb == "gather"}
        self.slots = {}
        self.wood_floor = 0
        for u in view.own:
            self.by_type[u.kind].append(u)
            if u.finished:
                self.complete.add(u.kind)
            self.items[u.kind] += 1
            for name in u.queue:
                self.items[name] += 1
                if name in self.types:
                    self.used += self.types[name].pop
                    item = self.types[name]
                    if (gov.siege_reserve and item.medium == "land" and not item.gathers
                            and item.attack and item.speed):
                        self.pending_land += 1
            spec = self.types[u.kind]
            if not spec.gathers and not u.inside and spec.speed and spec.attack:
                (self.land if spec.medium == "land" else self.ships).append(u)
        sources = getattr(gov, "harvest_sources", {})
        observed_sources = dict(getattr(view, "harvest_sources", ()) or ()) if sources else {}
        other_herds = {key for key, owner, live, _ in getattr(view, "livestock", ())
                       if live and owner != view.owner}
        for node in view.resources:
            target, kind, _, amount, medium, _ = node
            if target in other_herds:
                continue
            if not amount or (target in self.fields and not self.fields[target].finished):
                continue
            if medium == "land" and gov.avoid_harvest_fire and self.exposed(node[2]):
                continue
            role = self.book["worker" if medium == "land" else "fisher"]
            source_name = observed_sources.get(target)
            spec = sources.get(source_name) if source_name is not None else None
            capacity = _gather_capacity(
                spec, self.types[role], role, kind, medium,
                civ=view.civ, techs=view.techs,
            )
            if capacity is None:
                continue
            self.nodes[medium, kind].append(node)
            trips = (amount + capacity - 1) // capacity
            self.slots[target] = 1 if target in self.fields else min(gov.limits[medium], trips)
        for values in self.nodes.values():
            values.sort(key=lambda node: dist(node[2], gov.home))
        self.workers = [
            u
            for u in self.by_type[self.book["worker"]]
            if not u.inside and u.order.verb not in ("finish", "board")
        ]
        self.reach = Reach(gov, view, self.types, self.fields) if gov.gather_access else None
        if self.reach:
            self.reach.note([(u, self.known[u.order.target]) for u in view.own
                             if not u.inside and u.order.verb == "gather"
                             and u.order.target in self.known and not (u.cargo and self.halted(u))])
        self._worksites = {}
        self.siege = self.siege_project() if gov.siege_reserve else None
        self.site_failed = False

    def commit(self, gov):
        """Keep what this observation taught about access. Budgets work on a copied policy."""
        if self.reach:
            gov.attempts = self.reach.memory

    def shares(self):
        """Relative labor weights of this plan. A resource without one gets no worker."""
        return dict(zip(RESOURCES, self.book["labor"][self.age]))

    def worksites(self, kind):
        """Land sites of a resource that at least one worker can walk to, nearest home first."""
        nodes = self.nodes["land", kind]
        if not self.reach or not nodes or not self.workers:
            return nodes
        if kind not in self._worksites:
            self._worksites[kind] = [n for n in nodes
                                     if any(not self.reach.reason(u, n) for u in self.workers)]
        return self._worksites[kind]

    def siege_project(self):
        """Use only observed production sites. Never invent units outside the plan."""
        cap = self.plan["force"][self.age]
        cap -= cap // 3 if self.gov.shore else 0
        if (not self.opts["siege_cap"] or len(self.land) + self.pending_land >= cap
                or self.items[self.book["worker"]] * 2 < self.plan["workers"][self.age]
                or not self.items[self.book["base"]]):
            return None
        candidates = [self.types[name] for name in self.plan["army"][self.age]
                      if self.types[name].group == "siege" and self.types[name].medium == "land"]
        if not candidates or any(self.items[s.name] for s in candidates):
            return None
        producers = {s.producer for s in self.types.values() if s.producer}
        if not any(e.owner not in self.view.allies and e.kind in producers
                   and self.types[e.kind].medium == "land"
                   for e in (*self.view.visible, *self.view.memory)):
            return None
        for unit in candidates:
            if not unit.producer or unit.age > self.view.age or not set(unit.requires) <= self.complete:
                continue
            site = self.types[unit.producer]
            if site.age > self.view.age or not set(site.requires) <= self.complete:
                continue
            missing = not self.items[site.name]
            if missing and not self.workers:
                continue
            total = [n + (m if missing else 0) for n, m in zip(unit.cost, site.cost)]
            if all(need <= have + sum(n[3] for n in self.nodes["land", kind])
                   + sum(u.cargo for u in self.workers if u.cargo_kind == kind)
                   for kind, need, have in zip(RESOURCES, total, self.budget)):
                return unit
        return None

    def quotas(self, count, capacity, held=None, *, wood=0):
        """Allocate only open positions, accounting for workers already committed."""
        held = held or Counter()
        weights = dict(zip(RESOURCES, self.book["labor"][self.age]))
        ai = current_ai()
        if ai is not None:
            native = ai.quotas(RESOURCES, weights, count, capacity, held, wood)
            if native is not None:
                return native
        quota = Counter(wood=min(count, capacity["wood"], max(0, wood - held["wood"])))
        for _ in range(count - quota["wood"]):
            choices = [k for k in RESOURCES if weights[k] and quota[k] < capacity[k]]
            if not choices:
                break
            kind = max(choices, key=lambda k: weights[k] / (held[k] + quota[k] + 1))
            quota[kind] += 1
        return quota

    def recovery(self):
        """Find the next investment needed to cover the food workforce."""
        field = self.book["field"]
        item = self.types[field]
        supply = self.supplies.get(field)
        worker = self.book["worker"]
        farm_source = getattr(self.gov, "farm_sources", {}).get(field)
        farm_spec = getattr(self.gov, "harvest_sources", {}).get(farm_source) if farm_source else None
        if (
            not supply
            or supply[0] != "food"
            or _gather_capacity(
                farm_spec, self.types[worker], worker, supply[0], item.medium,
                civ=self.view.civ, techs=self.view.techs,
            ) is None
            or item.medium != "land"
            or item.age > self.view.age
        ):
            return None
        capacity = Counter(
            {kind: sum(self.slots[n[0]] for n in self.worksites(kind)) for kind in RESOURCES}
        )
        pending = sum(not u.finished for u in self.by_type[field])
        count = sum(u.id not in self.sent for u in self.workers) + pending
        food = capacity["food"] + pending
        capacity["food"] = count
        if self.quotas(count, capacity)["food"] <= food:
            return None
        # Prerequisites can have been lost well after the opening build order.
        for name in item.requires:
            if name not in self.complete:
                if name not in self.types or not self.types[name].footprint:
                    return None
                if not self.items[name]:
                    return name
        return field

    def send(self, unit, verb, target=0, *, point=None, item=""):
        if unit.id in self.sent:
            return False
        order = Order(unit.id, verb, target, point, item)
        # Preserve paths, cooldowns and harvest progress.
        self.sent[unit.id] = None if order == unit.order else order
        return True

    def affordable(self, item):
        return (
            item.age <= self.view.age
            and item.name not in self.disabled and item.name not in self.aliases
            and prerequisites(item, self.complete, self.aliases)
            and all(have >= need for have, need in zip(self.budget, item.cost))
        )

    def pay(self, item):
        self.budget = [v - n for v, n in zip(self.budget, item.cost)]

    def queue(self, name):
        name = self.aliases.get(name, name)
        tech = name in self.techs
        s = self.techs[name] if tech else self.types[name]
        if tech and (name in self.complete or self.items[name]):
            return False
        if not self.affordable(s) or (not tech and self.used + s.pop > self.view.limit):
            return False
        available = (u for site in production_sites(s, self.aliases) for u in self.by_type[site])
        for u in available:
            if u.finished and not u.queue and self.send(u, "research" if tech else "train", item=name):
                self.pay(s)
                if not tech:
                    self.used += s.pop
                self.items[name] += 1
                return True
        return False

    def exposed(self, point, width=0):
        """Potential fixed fire. Garrison strength is not observable."""
        for pos, spec in self.defenses:
            edges = (spec.footprint + width) / 2
            dx = max(0, abs(point[0] - pos[0]) - edges)
            dy = max(0, abs(point[1] - pos[1]) - edges)
            if hypot(dx, dy) <= spec.reach:
                return True
        return False

    def threatened(self, p, width):
        return self.gov.avoid_fire and self.exposed(p, width) or any(
            dist(p, e.pos) < self.opts["danger"]
            and self.types[e.kind].attack
            and not self.types[e.kind].gathers
            for e in self.enemies
        )

    def aim(self, group, production):
        """Native target choices for fight(), or None without the optional library."""
        ai = current_ai()
        if ai is None or not group or not self.enemies:
            return None
        base = self.book["base"]
        return ai.targets([
            (*u.pos, s.reach, s.sight, s.medium == "water", s.group == "siege")
            for u in group for s in (self.types[u.kind],)
        ], [
            (*e.pos, e.hp, s.medium == "water", bool(s.footprint), e.kind in production, e.kind == base)
            for e in self.enemies for s in (self.types[e.kind],)
        ])

    def site(self, name, center, extra=0):
        """Leave at least a one-tile aisle between buildings when possible."""
        grid, spec = self.gov.grid, self.types[name]
        width = spec.footprint
        occupied = set(getattr(self, "wall_clearance", ()))
        margin = set()
        for u in (*self.view.own, *self.view.visible):
            block = self.types[u.kind].footprint
            if block:
                cells = grid.footprint(u.pos, self.types[u.kind].dimensions)
                occupied.update(cells)
                if name != self.book["field"] or u.kind != name:
                    margin.update((x + dx, y + dy) for x, y in cells for dx, dy in CARDINAL)
            else:
                occupied.add((floor(u.pos[0]), floor(u.pos[1])))
        occupied.update((floor(x), floor(y)) for _, _, (x, y), n, *_ in self.view.resources if n)
        for u in self.view.memory:
            block = self.types[u.kind].footprint
            if block and self.gov.remember_structures:
                occupied.update(grid.footprint(u.pos, self.types[u.kind].dimensions))
            if (not block and self.gov.mobile_memory_s
                    and self.view.tick - u.tick <= self.gov.mobile_memory_s * self.view.hz):
                occupied.add((floor(u.pos[0]), floor(u.pos[1])))
        for (kind, point), tick in self.gov.placements.get(self.view.owner, {}).items():
            if tick < self.view.tick:
                occupied.update(grid.footprint(point, self.types[kind].dimensions))
        cx, cy = center
        candidates = []
        shift, vertical = (n % 2 / 2 for n in spec.dimensions)
        r = (12 if name == self.book["field"] else 8) + extra
        origin = floor(cx * self.gov.facing)
        ai = current_ai()
        if ai is not None:
            native = ai.sites(
                grid, spec, center, r, self.gov.facing, occupied, margin, self.opts["danger"],
                [e.pos for e in self.enemies
                 if self.types[e.kind].attack and not self.types[e.kind].gathers],
                [(*pos, s.footprint, s.reach) for pos, s in self.defenses] if self.gov.avoid_fire else ())
            if native is not None:
                # Every point that could be the best is listed. Decide with exact distances.
                points = [p for p, unsure in native if not (unsure and self.threatened(p, width))]
                if not points:
                    return None, set()
                return min(points, key=lambda p: dist(p, center) + (
                    0 if margin.isdisjoint(grid.footprint(p, spec.dimensions)) else 6)), occupied
        buildable = getattr(grid, "buildable", grid.open)
        for i in range(origin - r, origin + r + 1):
            for j in range(floor(cy) - r, floor(cy) + r + 1):
                p = (i + shift) * self.gov.facing, j + vertical
                cells = grid.footprint(p, spec.dimensions)
                if not occupied.isdisjoint(cells) or not all(
                    buildable(x, y, spec.medium) for x, y in cells
                ):
                    continue
                if spec.medium == "water" and not any(
                    grid.open(x + dx, y + dy, "land") for x, y in cells for dx, dy in CARDINAL
                ):
                    continue
                if self.threatened(p, width):
                    continue
                score = dist(p, center) + (0 if margin.isdisjoint(cells) else 6)
                candidates.append((score, p))
        if not candidates:
            return None, set()
        return min(candidates, key=lambda pair: pair[0])[1], occupied

    def site_extra(self, name):
        """Extra radius for one retry after the normal search found no point."""
        siege = self.siege and name == self.siege.producer
        extra = self.gov.siege_site_extra if siege else 0
        if self.gov.site_fallback:
            wider, min_age, names = self.gov.site_fallback
            if self.view.age >= min_age and name in {self.aliases.get(n, n) for n in names}:
                extra = max(extra, wider)
        return extra

    def survey(self, point, width):
        """Tile centers that no finished, unembarked observer can check right now."""
        observers = [(u.pos, self.types[u.kind].sight) for u in self.view.own
                     if u.finished and not u.inside]
        return tuple((x + .5, y + .5) for x, y in self.gov.grid.footprint(point, width)
                     if not any(dist((x + .5, y + .5), pos) <= reach for pos, reach in observers))

    def builder(self, available, point):
        def rank(u):
            # Keep a builder who is already approaching this site.
            distance = round(dist(u.pos, point), 6)
            sight = self.types[u.kind].sight
            moving = u.order.verb == "move" and dist(u.order.point, point) <= sight
            farmer = u.order.verb == "gather" and u.order.target in self.fields
            return farmer, not moving, u.order.verb == "gather", distance, u.id

        return min(available, key=rank)

    def _unsafe_node(self, pos):
        if (self.gov.avoid_fire or self.gov.avoid_harvest_fire) and self.exposed(pos):
            return True
        return any(
            dist(pos, e.pos) < self.opts["danger"]
            and self.types[e.kind].attack
            and not self.types[e.kind].gathers
            for e in self.enemies
        )

    def _patch_remaining(self, start, candidates):
        by_cell = defaultdict(list)
        for node in candidates:
            by_cell[floor(node[2][0]), floor(node[2][1])].append(node)
        root = floor(start[2][0]), floor(start[2][1])
        seen = {root}
        stack = [root]
        total = 0
        while stack:
            cx, cy = stack.pop()
            for node in by_cell.get((cx, cy), ()):
                total += node[3]
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    if dx == 0 and dy == 0:
                        continue
                    nb = (cx + dx, cy + dy)
                    if nb in by_cell and nb not in seen:
                        seen.add(nb)
                        stack.append(nb)
        return total

    def halted(self, u):
        """A load that can only wait for a drop-off. An unfinished trip keeps working."""
        node = self.known.get(u.order.target) if u.order.verb == "gather" else None
        if u.order.verb == "gather" and node is None:
            return u.cargo >= self.types[u.kind].capacity
        if node is None or not node[3] or node[1] != u.cargo_kind:
            return True
        sources = getattr(self.gov, "harvest_sources", {})
        name = dict(getattr(self.view, "harvest_sources", ()) or ()).get(node[0]) if sources else None
        capacity = _gather_capacity(
            sources.get(name) if name is not None else None, self.types[u.kind], u.kind,
            node[1], node[4], civ=self.view.civ, techs=self.view.techs,
        )
        return capacity is None or u.cargo >= capacity

    def restore(self, available, *, last=False):
        """Reopen a drop-off once full loads have nowhere to go. True if a builder was committed.

        Idle workers come first, along with a builder already on its way. Only when there is
        none may a worker with a stalled load do it, keeping the load. Nobody is taken off a
        harvest or a delivery that still works. Without a legal, affordable building nothing
        changes. While other workers are available, their normal plan also goes first
        (``last`` is the call after it), unless the loads that pay for drop-offs are stalled.
        """
        gov, view = self.gov, self.view
        if gov.carriers:
            gov.carriers &= {u.id for u in view.own if u.cargo}
        depots = [u for u in view.own
                  if self.types[u.kind].accepts and self.types[u.kind].medium == "land"]
        served = {kind for u in depots if u.finished for kind in self.types[u.kind].accepts}
        loads, stalled = Counter(), []
        for u in self.workers:
            kind = u.cargo_kind if u.cargo else (
                self.known[u.order.target][1]
                if u.order.verb == "gather" and u.order.target in self.known else "")
            if not kind or kind in served:
                continue
            loads[kind] += 1
            if u.cargo and u.id not in self.sent and self.halted(u):
                stalled.append(u)
        if not stalled:
            return False
        # A gatherer already heading home keeps its gather order. A direct one reads "drop".
        unloading = {u.id for u in available
                     if u.order.verb == "drop" and u.cargo and u.cargo_kind in served}
        free = [u for u in available if u.order.verb in ("idle", "move") and not u.cargo
                or u.order.verb == "move" and u.id in gov.carriers]
        crew = free or stalled
        walking = any(u.id in gov.carriers and u.order.verb == "move" for u in available)
        defer = len(available) > len(unloading) and not walking and not last

        def commit(u):
            if u.cargo:
                gov.carriers |= {u.id}

        # A paid foundation is the remedy already. Resume it if its builder was lost.
        working = {u.order.target for u in view.own if u.order.verb == "finish"}
        for f in depots:
            spec = self.types[f.kind]
            if f.finished or not any(kind in loads for kind in spec.accepts):
                continue
            if f.id not in working:
                if defer and not unloading:
                    return False  # The normal plan resumes it, with any available worker.
                if gov.avoid_fire and self.exposed(f.pos, spec.footprint):
                    continue
                u = self.builder(crew, f.pos)
                self.send(u, "finish", f.id)
                commit(u)
                return True
            for kind in spec.accepts:
                loads.pop(kind, None)
        if not any(u.cargo_kind in loads for u in stalled):
            return False

        base = self.aliases.get(self.book["base"], self.book["base"])
        depot_names = (self.aliases.get(n, n) for n in self.book["depots"].values())
        names = dict.fromkeys((*(() if self.items[base] else (base,)), *depot_names))
        specs = [s for s in (self.types[n] for n in names)
                 if s.footprint and s.medium == "land" and any(kind in loads for kind in s.accepts)]
        # Spending the last wood on a mill would strand the wood for every later camp.
        currency = {kind for s in specs for kind, n in zip(RESOURCES, s.cost) if n}
        if defer and not any(kind in loads for kind in currency):
            return False
        specs.sort(key=lambda s: (
            s.name != base,
            not any(kind in loads and kind in currency for kind in s.accepts),
            -sum(loads[kind] for kind in s.accepts),
        ))
        for s in specs:
            if not self.affordable(s):
                continue
            nodes = [n for kind in s.accepts if kind in loads for n in self.worksites(kind)
                     if not self._unsafe_node(n[2])]
            patch = min(nodes, default=None, key=lambda n: (
                n[0] not in self.claims, n[0] in self.fields, dist(n[2], gov.home)))
            anchors = [gov.home] if s.name == base or patch is None else [patch[2], gov.home]
            for anchor in anchors:
                p, occupied = self.site(s.name, anchor)
                if not p and (extra := self.site_extra(s.name)):
                    p, occupied = self.site(s.name, anchor, extra)
                if not p:
                    continue
                u = self.builder(crew, p)
                verb = self.start(u, s, p, occupied)
                if not verb:
                    continue
                if verb == "move":
                    self.pay(s)  # Hold the price until the builder arrives.
                commit(u)
                return True
        return False

    def start(self, u, s, p, occupied):
        """Lay a foundation, or walk to where its site can be seen. Returns the verb sent."""
        grid = self.gov.grid
        sight = self.types[u.kind].sight
        close = dist(u.pos, p) <= sight
        cells = grid.footprint(p, s.dimensions)
        if self.gov.survey_building:
            unseen = self.survey(p, s.dimensions)
        elif close and hasattr(grid, "explored"):
            # Imported layouts expose only the seat's exploration mask.
            # The site centre can be in range while its corners are unknown.
            unseen = tuple((x+.5, y+.5) for x, y in cells if grid.explored[y][x] != "1")
        else:
            unseen = ()
        if close and not unseen:
            self.send(u, "build", point=p, item=s.name)
            self.pay(s)
            return "build"
        occupied.update(cells)
        approach = grid.around(p, sight, "land", occupied, self.gov.facing)
        if unseen:
            if self.gov.survey_building:
                approach = [q for q in approach if all(dist(q, tile) <= sight for tile in unseen)]
            else:
                # A large lot may have no single vantage point. Gain as much
                # information as possible before the next siting decision.
                targets = {q: sum(dist(q, t) <= sight for t in unseen) for q in approach}
                best = max(targets.values(), default=0)
                if not best:
                    return ""
                approach = [q for q in approach if targets[q] == best]
        if not approach:
            return ""
        self.send(u, "move", point=min(approach, key=lambda q: dist(q, u.pos)))
        return "move"

    def build(self):
        rescue = self.recovery()
        if rescue:
            wood = self.types[rescue].cost[1]
            arriving = sum(u.cargo for u in self.workers if u.cargo_kind == "wood")
            if self.budget[1] + arriving >= wood or self.worksites("wood"):
                self.wood_floor = wood
        available = [
            u
            for u in self.workers
            if u.id not in self.sent and not (u.order.verb == "gather" and u.cargo)
        ]
        if (not self.restore(available) and available
                and not self.develop(available, rescue)):
            self.restore(available, last=True)

    def develop(self, available, rescue):
        """The normal building plan. True if it committed a builder or awaits earlier sites."""
        base, house, field = self.book["base"], self.book["house"], self.book["field"]
        working = {u.order.target for u in self.view.own if u.order.verb == "finish"}
        pending = [u for u in self.view.own if not u.finished]
        for f in pending:
            if f.id not in working:
                if self.gov.avoid_fire and self.exposed(f.pos, self.types[f.kind].footprint):
                    continue
                self.send(self.builder(available, f.pos), "finish", f.id)
                return True
        if len(pending) >= max(1, len(self.workers) // 8):
            return True
        home = self.gov.home
        shore = self.gov.shore
        choices = []
        if not self.items[base]:
            choices.append((base, home))
        if rescue:
            choices.append((rescue, home))
        capacity = self.view.limit + sum(self.types[u.kind].housing for u in pending)
        if capacity < self.gov.cap and capacity - self.used <= max(1, self.view.age):
            choices.append((house, home))
        if self.use_progression:
            seen = {name for name, _ in choices}
            for name in self.progression:
                spec = self.types.get(name)
                if not spec or not spec.footprint or name in seen:
                    continue
                if spec.medium == "water":
                    if not shore:
                        continue
                    desired = (home[0], shore + 1.5)
                else:
                    desired = home
                choices.append((name, desired))
                seen.add(name)
        else:
            for name in self.book["develop"][self.age]:
                if not self.items[name]:
                    choices.append((name, home))
        if shore and not self.items[self.book["port"]]:
            choices.append((self.book["port"], (home[0], shore + 1.5)))
        # Expand when the working patch moves beyond the previous drop-offs.
        camp_dist = self.opts["camp_distance"]
        for kind, depot in self.book["depots"].items():
            if not self.items[depot]:
                continue
            depots = self.by_type[depot]
            uncovered = [
                node for node in self.worksites(kind)
                if node[0] not in self.fields
                and node[3] > 0
                and not self._unsafe_node(node[2])
                and all(dist(u.pos, node[2]) >= camp_dist for u in depots)
            ]
            for node in uncovered:
                target, _, pos, amount, *_ = node
                if target not in self.claims:
                    continue
                remaining = amount
                if remaining < self.opts["min_remaining"]:
                    remaining = self._patch_remaining(node, uncovered)
                if remaining < self.opts["min_remaining"]:
                    continue
                choices.append((depot, pos))
                break
        producers = Counter()
        for name in self.plan["army"][self.age]:
            unit = self.types[self.aliases.get(name, name)]
            if unit.name in self.disabled:
                continue
            sites = [s for s in production_sites(unit, self.aliases) if s not in self.disabled]
            if sites:
                producers[next((s for s in sites if self.items[s]), sites[0])] += 1
        for name in producers:
            if not self.items[name]:
                choices.append((name, home))
        if self.view.age >= 3 and len(self.workers) >= 18:
            for name in producers:
                if self.items[name] < 2 and self.budget[1] > 490:
                    choices.append((name, home))
            if self.items[base] < 2 and self.budget[1] > 620:
                choices.append((base, (home[0] + 9 * self.gov.facing, home[1] - 5)))
        for name, desired in choices:
            name = self.aliases.get(name, name)
            s = self.types[name]
            if not self.affordable(s):
                continue
            if (
                name != rescue
                and self.items[base]
                and s.cost[1] > max(0, self.budget[1] - self.wood_floor)
            ):
                continue
            if name == field:
                spent = [
                    u
                    for target, u in self.fields.items()
                    if u.kind == field
                    and u.finished
                    and target in self.known
                    and not self.known[target][3]
                ]
                free = [u for u in spent if u.resource_id not in self.claims]
                if free:
                    site = min(free, key=lambda u: dist(u.pos, home))
                    self.send(self.builder(available, site.pos), "renew", site.id)
                    self.pay(s)
                    self.wood_floor = 0
                    return True
                if spent:
                    # The last load still owns the site. Wait for a new observation.
                    continue
            if name in self.book["depots"].values() and desired == home:
                for kind in s.accepts:
                    sites = [n for n in self.worksites(kind) if n[0] not in self.fields]
                    if sites:
                        desired = sites[0][2]
                        break
            if self.gov.avoid_fire and name in self.book["depots"].values() and self.exposed(desired):
                continue
            p, occupied = self.site(name, desired)
            if not p:
                if extra := self.site_extra(name):
                    p, occupied = self.site(name, desired, extra)
                if self.siege and name == self.siege.producer:
                    self.site_failed = not p
            if not p:
                continue
            if (
                name in self.book["depots"].values()
                and self.items[name]
                and dist(p, desired) >= self.opts["camp_distance"]
            ):
                continue
            verb = self.start(self.builder(available, p), s, p, occupied)
            if not verb:
                if self.siege and name == self.siege.producer:
                    self.site_failed = True
                continue
            if verb == "build" and name == rescue:
                self.wood_floor = 0
            return True
        return False

    def assign_sites(self, workers, medium):
        """Keep paid trips and existing claims. Redistribute surplus workers only."""
        sites = {kind: self.nodes[medium, kind] for kind in RESOURCES}
        free = {n[0]: self.slots[n[0]] for nodes in sites.values() for n in nodes}
        for target in self.claims & self.fields.keys():
            if target in free:
                free[target] = 0  # A new owner can take over on the next observation.
        held = Counter()
        candidates = []
        lost = {}  # worker -> site it cannot walk to
        for u in workers:
            if u.id in self.sent or u.inside or u.order.verb in ("finish", "board", "drop"):
                continue
            target = u.order.target
            current = self.known.get(target) if u.order.verb == "gather" else None
            if current and self.reach and self.stuck(u, current):
                if self.reach.may_leave(u):
                    lost[u.id] = current
                    candidates.append((u, None))
                continue  # Otherwise it was moved a moment ago. Let that settle first.
            if current and (u.cargo or (target in self.fields and target in free)):
                if target in free:
                    held[current[1]] += 1
                    free[target] = max(0, free[target] - 1)
                continue
            candidates.append((u, current))

        if self.reach:
            # Slots nobody can walk to are no capacity, and workers without any site no labor.
            crew, candidates = candidates, []
            opened, groups = {kind: set() for kind in RESOURCES}, {}
            for u, current in crew:
                key = ("lost", u.id) if u.id in lost else self.reach.group(u)
                if key not in groups:
                    groups[key] = False
                    for kind, nodes in sites.items():
                        found = [n[0] for n in nodes if free[n[0]] and self.suits(u, n, lost)]
                        opened[kind].update(found)
                        groups[key] |= bool(found)
                mine = groups[key]
                if mine or u.id not in lost and u.order.verb == "gather":
                    candidates.append((u, current))
                else:
                    if u.id not in lost and (why := next(
                            (why for nodes in sites.values() for n in nodes
                             if free[n[0]] and (why := self.reach.reason(u, n))), "")):
                        self.reach.wait(u, why)     # sites are open, but none to this worker
                    self.rest(u, medium, lost)
            capacity = Counter({k: sum(free[t] for t in found) for k, found in opened.items()})
        else:
            capacity = Counter({k: sum(free[n[0]] for n in nodes) for k, nodes in sites.items()})
        if medium == "water":
            quota = Counter(food=min(len(candidates), capacity["food"]))
        else:
            wood = self.gov.woodcutters if self.budget[1] < self.wood_floor else 0
            quota = self.quotas(len(candidates), capacity, held, wood=wood)

        idle = []
        for u, current in candidates:
            if current and quota[current[1]] and free.get(current[0], 0):
                quota[current[1]] -= 1
                free[current[0]] -= 1
            else:
                idle.append(u)
        for u in idle:
            if self.reach:
                node = self.accessible(u, sites, free, quota, lost)
            else:
                kind = max(RESOURCES, key=lambda k: quota[k])
                node = min(
                    (n for n in sites[kind] if free[n[0]]),
                    key=lambda n: (n[0] not in self.fields, round(dist(u.pos, n[2]), 6)),
                ) if quota[kind] else None
            if not node:
                self.rest(u, medium, lost)
                continue
            if self.send(u, "gather", node[0]) and u.id in lost:
                self.reach.leave(u, self.reach.reason(u, lost[u.id]), node[0])
            free[node[0]] -= 1
            quota[node[1]] = max(0, quota[node[1]] - 1)

    def rest(self, u, medium, lost):
        """No site is left for this worker."""
        if u.id in lost:
            # Keep the order: the engine goes on by itself as soon as a way opens.
            self.reach.wait(u, self.reach.reason(u, lost[u.id]))
        elif u.order.verb == "gather":
            self.send(u, "idle")
        elif u.id in self.gov.carriers and any(
            d.finished and self.types[d.kind].medium == medium
            and u.cargo_kind in self.types[d.kind].accepts for d in self.view.own
        ):
            # No site is left to send it back to, so return its kept load directly.
            self.send(u, "drop")

    def stuck(self, u, node):
        """Whether to take a worker off a site it cannot walk to. Never from a delivery."""
        return bool(self.reach.reason(u, node)) and not (u.cargo and self.halted(u))

    def suits(self, u, node, lost):
        """A site this worker can walk to, without giving up a load it has already taken."""
        if self.reach.reason(u, node):
            return False
        # With another resource it delivers first, which needs a drop-off within its reach.
        return (u.id not in lost or not u.cargo or node[1] == u.cargo_kind
                or self.reach.unloading(u, self.view.own))

    def accessible(self, u, sites, free, quota, lost):
        """Nearest site as usual, but only among those this worker can walk to."""
        def nearest(kind):
            return min(
                (n for n in sites[kind] if free[n[0]] and self.suits(u, n, lost)),
                key=lambda n: (n[0] not in self.fields, self.reach.rank(u, n),
                               round(dist(u.pos, n[2]), 6)),
                default=None)

        planned = sorted((k for k in RESOURCES if quota[k]), key=lambda k: -quota[k])
        if u.id in lost and u.cargo:
            planned = [u.cargo_kind, *(k for k in planned if k != u.cargo_kind)]
        for kind in planned:
            if node := nearest(kind):
                return node
        if not planned and u.id not in lost:
            return None
        # Its share of the plan lies out of reach. Work on something the plan also wants,
        # and stay there: the place cannot change with every step of the way.
        shares = self.shares()
        wanted = sorted((k for k in RESOURCES if shares.get(k)), key=lambda k: -shares[k])
        current = self.known.get(u.order.target) if u.order.verb == "gather" else None
        if (current and current[1] in wanted and free.get(current[0], 0)
                and self.suits(u, current, lost)):
            return current
        return next((node for k in wanted if (node := nearest(k))), None)

    def gather(self):
        self.assign_sites(self.workers, "land")
        fishers = self.by_type[self.book["fisher"]]
        if fishers:
            self.assign_sites(fishers, "water")

    def produce(self):
        self.budget[1] = max(0, self.budget[1] - self.wood_floor)
        worker, fisher = self.book["worker"], self.book["fisher"]
        age = self.age
        if self.items[worker] < self.plan["workers"][age]:
            self.queue(worker)
        ordered = False
        if self.siege and not self.site_failed:
            ordered = self.queue(self.siege.name)
            if not ordered:
                # Keep enough to pay for one workshop and its first siege unit.
                site = self.types[self.siege.producer]
                missing = not self.items[site.name] and not any(
                    o and o.verb == "build" and o.item == site.name for o in self.sent.values()
                )
                self.budget = [max(0, v - n - (m if missing else 0))
                               for v, n, m in zip(self.budget, self.siege.cost, site.cost)]
        if self.items[fisher] < self.plan["fish"] and self.gov.shore:
            self.queue(fisher)
        if self.use_progression:
            promo = self.techs[self.age_target] if self.age_target else None
            worker_spec = self.types.get(worker)
            worker_trainable = (
                worker_spec is not None
                and worker not in self.disabled
                and worker not in self.aliases
                and worker_spec.age <= self.view.age
            )
            ready = self.items[worker] >= self.plan["workers"][age] or not worker_trainable
            if promo and ready and not self.items[promo.name]:
                if promo.name in self.progression:
                    if not self.queue(promo.name):
                        self.budget = [max(v - n, 0) for v, n in zip(self.budget, promo.cost)]
                elif self.age_ready_to_save:
                    self.budget = [max(v - n, 0) for v, n in zip(self.budget, promo.cost)]
            for name in self.progression:
                if name in self.techs and name != self.age_target and self.queue(name):
                    break
        else:
            promotion = next((t for t in self.techs.values()
                              if t.new_age == self.view.age + 1 and t.name not in self.disabled), None)
            ready = self.items[worker] >= self.plan["workers"][age]
            if (promotion and ready and not self.items[promotion.name]
                    and prerequisites(promotion, self.complete, self.aliases)):
                if not self.queue(promotion.name):
                    self.budget = [max(v - n, 0) for v, n in zip(self.budget, promotion.cost)]
            for name in self.book["upgrades"]:
                t = self.techs[name]
                if t.convert and t.convert[1] not in self.plan["army"][age]:
                    continue
                if (not promotion or self.view.age >= 3 or self.items[promotion.name]) and self.queue(name):
                    break
        force = self.plan["force"][age]
        fleet_size = force // 3 if self.gov.shore else 0
        for units, limit, key in (
            (self.ships, fleet_size, "fleet"),
            (self.land, force - fleet_size, "army"),
        ):
            names = self.plan[key][age]
            pending = self.pending_land + int(ordered) if key == "army" else 0
            if not names or len(units) + pending >= limit:
                continue
            weights = Counter()
            for requested in names:
                name = self.aliases.get(requested, requested)
                if name not in self.disabled:
                    # Count the actual unit and pending orders against this line's
                    # weight. Otherwise an unavailable tier always looks empty.
                    weights[self.available_tier(name) if self.use_progression else name] += 1
            for name in sorted(weights, key=lambda n: self.items[n] / weights[n]):
                if (self.types[name].group == "siege"
                        and (self.items[name] >= self.opts["siege_cap"] or (ordered and key == "army"))):
                    continue
                if self.queue(name):
                    break

    def available_tier(self, name):
        """Resolve a locked tier before balancing the army. Budget is checked by queue()."""
        spec = self.types[name]
        if prerequisites(spec, self.complete, self.aliases):
            return name
        seen, pending = {name}, [name]
        while pending:
            after = pending.pop(0)
            for tech in self.techs.values():
                for before, upgraded in tech.upgrades:
                    if upgraded == after and before not in seen and before not in self.disabled:
                        seen.add(before)
                        pending.append(before)
                        base = self.types[before]
                        if (before not in self.aliases and base.age <= self.view.age
                                and prerequisites(base, self.complete, self.aliases)):
                            return before
        return name

    def release_workers(self, host):
        """Use observed occupancy to free a real doorway. Never revoke a worker's paid trip."""
        crew = [u for u in self.view.own if u.inside == host.id]
        if not crew:
            return
        grid = Grid(self.gov.grid.rows)
        def cell(p):
            return floor(p[0]), floor(p[1])

        taken = Counter()
        for u in (*self.view.own, *self.view.visible):
            spec = self.types[u.kind]
            if spec.footprint:
                if u.kind not in self.gov.rules.supplies:
                    for tile in self.gov.grid.path_tiles(u.pos, u.kind, spec.dimensions):
                        grid.solid[tile] = 1
            elif not getattr(u, "inside", 0) and spec.medium == "land":
                taken[cell(u.pos)] += 1
        reach = 1.75 + self.types[host.kind].footprint / 2
        doors = {cell(p) for p in grid.around(host.pos, reach, "land")}
        if doors - taken.keys():
            self.send(host, "unload")
            return
        candidates = [
            u for u in self.workers if u.order.verb == "idle" and u.id not in self.sent
            and not u.cargo and cell(u.pos) in doors and taken[cell(u.pos)] == 1
        ]
        if not candidates:
            return
        # Stay close, on a clear line and out of known fire. No direct assignment
        # of positions or inquiry about whether the engine would accept an order.
        destinations = [
            p for p in grid.around(host.pos, reach + 2.5, "land", doors | taken.keys(), self.gov.facing)
            if not self.exposed(p) and not any(
                self.types[e.kind].attack and not self.types[e.kind].gathers
                and dist(p, e.pos) <= self.opts["danger"] for e in self.enemies
            )
        ]
        options = sorted(
            (round(dist(u.pos, p), 6), u.id, i, u)
            for u in candidates for i, p in enumerate(destinations)
            if grid.straight(u.pos, p, "land")
        )
        chosen = set()
        for _, _, i, worker in options:
            if i not in chosen and self.send(worker, "move", point=destinations[i]):
                chosen.add(i)
                if len(chosen) >= len(crew):
                    return

    def shelter(self):
        """Under local pressure, exchange a few worker-seconds for defensive fire."""
        for host in self.by_type[self.book["base"]]:
            s = self.types[host.kind]
            if not s.garrison or not host.finished:
                continue
            danger = any(
                self.types[t.kind].attack
                and not self.types[t.kind].gathers
                and dist(host.pos, t.pos) <= s.reach + s.footprint / 2 + 1
                for t in self.enemies
            )
            if not danger:
                if host.capacity_used:
                    if self.gov.clear_exits:
                        self.release_workers(host)
                    else:
                        self.send(host, "unload")
                continue
            pending = sum(u.order.verb == "board" and u.order.target == host.id for u in self.view.own)
            room = min(s.garrison, self.opts["shelter"]) - host.capacity_used - pending
            nearby = [
                u for u in self.workers if dist(u.pos, host.pos) < s.sight and u.id not in self.sent
            ]
            for u in sorted(nearby, key=lambda a: dist(a.pos, host.pos))[: max(0, room)]:
                self.send(u, "board", host.id)

    def fight(self):
        """Simple observable opposition. Explicitly a baseline, not a trained controller."""
        production = {s.producer for s in self.types.values() if s.producer}
        for group in (self.land, self.ships):
            picks = self.aim(group, production)
            for i, u in enumerate(group):
                s = self.types[u.kind]
                sea = s.medium == "water"
                if picks is not None and picks[i] >= 0:
                    self.send(u, "attack", self.enemies[picks[i]].id)
                    continue
                opponents = [] if picks is not None and picks[i] == -1 else [
                    x
                    for x in self.enemies
                    if self.types[x.kind].medium == s.medium
                    or s.reach >= 2
                    and dist(u.pos, x.pos) <= s.reach + 1
                ]
                if opponents:

                    def rank(v):
                        rival = self.types[v.kind]
                        d = dist(v.pos, u.pos)
                        if s.group == "siege":
                            return (
                                not rival.footprint,
                                v.kind not in production,
                                v.kind != self.book["base"],
                                d,
                                v.hp,
                            )
                        return (d > s.sight + 1, bool(rival.footprint), d, v.hp)

                    self.send(u, "attack", min(opponents, key=rank).id)
                elif len(group) >= (2 if sea else self.plan["wave"]) or dist(u.pos, self.gov.home) > 12:
                    # Sweep multiple enemy starting areas if no contact is visible.
                    sweep = int(self.view.tick / (self.opts["search_s"] * self.view.hz))
                    x, y = self.gov.opponents[sweep % len(self.gov.opponents)]
                    offsets = [(0, -3.5), (8, -5), (-8, 0), (0, 4), (-5, -8)]
                    dx, dy = offsets[(sweep // len(self.gov.opponents)) % len(offsets)]
                    dx *= self.gov.facing
                    point = (
                        (x + dx, self.gov.shore + 4.5)
                        if sea and self.gov.shore is not None
                        else (x + dx, y + dy)
                    )
                    memories = [
                        e
                        for e in self.view.memory
                        if e.owner not in self.view.allies
                        and self.types[e.kind].medium == s.medium
                        and self.view.tick - e.tick < 45 * self.view.hz
                    ]
                    if memories:
                        point = min(memories, key=lambda e: dist(u.pos, e.pos)).pos
                    self.send(u, "assault", point=point)
                else:
                    self.send(u, "guard")

    def orders(self):
        self.shelter()
        self.build()
        self.gather()
        self.produce()
        self.fight()
        return [o for o in self.sent.values() if o is not None]
