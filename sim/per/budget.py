"""Translate explicit economic requests into locally affordable, actor-specific orders."""
from __future__ import annotations

from collections import Counter
from copy import copy
from math import dist

from ..map import Grid
from ..rules import RESOURCES, producers
from ..settlement import Decisions
from .bindings import LABOR
from .language import ScriptError


def queue_limit(settings, research):
    """SN 264 counts waiting items in addition to the active job. SN 306
    permits research to share that capacity, never to exceed it.
    """
    if research and settings.get("sn-enable-research-queue", 0) != 1:
        return 1
    return 1 + min(4, max(0, settings.get("sn-enable-training-queue", 0)))


class Budget(Decisions):
    """Reuse public site search and worker allocation, never Governor.orders or its build plan."""

    def __init__(self, scan, view):
        self.sn = scan.strategic
        gov = copy(scan.support)
        self.public_types = gov.rules.types
        gov._profile, gov._seat_key = scan.profile, (view.civ, view.techs)
        types, _, _, _, lines, _ = scan.profile
        if lines:
            gov.book = gov.book.copy()
            for role in ("worker", "fisher", "base", "house", "field", "port"):
                gov.book[role] = lines.get(gov.book[role], gov.book[role])
            gov.book["depots"] = {r: lines.get(n, n) for r, n in gov.book["depots"].items()}
        for medium in {n[4] for n in view.resources if n[3]}:
            role = "worker" if medium == "land" else "fisher"
            if gov.book[role] not in types:
                raise ScriptError(f"opening role {role} needs a type for observed {medium} resources")
        # Reserve sites only within this pass. The next View is the source of truth.
        gov.grid = Grid(gov.grid.rows)
        super().__init__(gov, view)
        self.disabled = self.disabled.union(view.disabled)
        self.ready = Counter(u.kind for u in view.own if u.finished)
        self.cap = view.pop_cap or gov.cap
        self.military = sum(self.types[u.kind].pop for u in view.own if not self.types[u.kind].gathers)
        self.ranked_sites = {}
        self.wall_clearance = set()
        self.renewing = set()
        self.failures = []

    def _released_before_task(self, worker):
        """The seat submits sent.values() in insertion order."""
        for actor, order in self.sent.items():
            if actor == worker.id:
                break
            if actor == worker.inside:
                return order is not None and order.verb == "unload" and order.target in (0, worker.id)
        return False

    def gather_unassigned(self):
        """Count protected workers and their claims without re-tasking them.

        A reserved actor has either a new command or (for None) its current
        order. Ignoring these actors biases every one-worker allocation to the
        highest percentage and can allocate a second worker to a full site.
        """
        self.reserved_labor = Counter()
        original = self.slots
        self.slots = original.copy()
        try:
            for u in self.view.own:
                if u.id not in self.sent:
                    continue
                order = self.sent[u.id] or u.order
                if order.verb != "gather" or order.target not in self.slots:
                    continue
                target = order.target
                # The pre-command view still has the departing worker inside.
                # Hold its exclusive field for this scan only. The world checks
                # the exit and task separately, and may reject either one.
                if u.inside and (self.sent[u.id] is None or target not in self.fields
                                 or not self._released_before_task(u)):
                    continue
                self.slots[target] = max(0, self.slots[target]-1)
                node = self.known[target]
                if node[4] == "land":
                    self.reserved_labor[node[1]] += 1
            self.gather()
        finally:
            self.slots = original
            del self.reserved_labor

    def quotas(self, count, capacity, held=None, *, wood=0):
        if hasattr(self, 'reserved_labor'):
            held = (held or Counter()) + self.reserved_labor
        if not any(k in self.sn for k in LABOR):
            return super().quotas(count, capacity, held, wood=wood)
        weights = self.shares()
        chosen, held = Counter(), held or Counter()
        for _ in range(count):
            available = [r for r in RESOURCES if weights[r] and chosen[r] < capacity[r]]
            if not available:
                break
            r = max(available, key=lambda k: weights[k] / (1 + chosen[k] + held[k]))
            chosen[r] += 1
        return chosen

    def shares(self):
        if not any(k in self.sn for k in LABOR):
            return super().shares()
        return {r: max(0, self.sn.get(k, 0)) for r, k in zip(RESOURCES, LABOR)}

    def production_site(self, verb, name):
        tech = verb == "research"
        item = (self.techs if tech else self.types).get(name)
        if not item or not self.affordable(item):
            return None
        if tech:
            if name in self.complete or self.items[name] or (item.new_age and item.age != self.view.age):
                return None
        elif item.footprint or (item.pop and self.used + item.pop > self.view.limit):
            return None
        limit = queue_limit(self.sn, tech)
        sites = [u for kind in producers(item, self.aliases) for u in self.by_type[kind] if u.finished and not u.inside
                 and u.id not in self.sent and len(u.queue) < limit]
        return min(sites, key=lambda u: (len(u.queue), u.id), default=None)

    def build_site(self, name, *, carrying=False, local_wood=None):
        spec = self.types.get(name)
        if not spec or not spec.footprint or not self.affordable(spec):
            return None
        if name in self.ranked_sites:
            return self.ranked_sites[name]
        candidates = [w for w in self.workers if w.id not in self.sent and w.finished and not w.cargo]
        if not candidates and carrying:
            candidates = [w for w in self.workers if w.id not in self.sent and w.finished
                          and w.order.verb in ("gather", "idle")]
        if not candidates:
            return None
        if name in self.gov.rules.supplies:
            for field in self.by_type[name]:
                node = self.known.get(field.resource_id)
                if (node and not node[3] and field.finished and field.resource_id not in self.claims
                        and field.id not in self.renewing):
                    return self.builder(candidates, field.pos), "renew", field.id
        center = self.gov.home
        wood_site = False
        if spec.medium == "water":
            if self.gov.shore is None:
                return None
            center = center[0], self.gov.shore + spec.footprint / 2
        elif name in self.book["depots"].values():
            nodes = [n for r in spec.accepts for n in self.worksites(r) if n[0] not in self.fields]
            if nodes:
                node = min(nodes, key=lambda n: dist(n[2], center))
                center = node[2]
                wood_site = node[1] == "wood" and name == self.book["depots"].get("wood")
        nearby = min(candidates, key=lambda u: dist(u.pos, center))
        result = None
        for attempt, origin in enumerate((center, nearby.pos)):
            point, _ = self.site(name, origin)
            if point is None or self.gov.survey_building and self.survey(point, spec.dimensions):
                continue
            builders = [w for w in candidates if dist(w.pos, point) <= self.types[w.kind].sight]
            # Only a real, automatic, wood-side placement may ask the PER
            # host for a carrier. An empty worker in sight always wins.
            if not builders and not attempt and wood_site and carrying and local_wood is not None:
                builders = local_wood(point)
            if builders:
                result = self.builder(builders, point), "build", point
                break
        self.ranked_sites[name] = result
        return result

    def can(self, verb, name):
        if verb == "build":
            return self.build_site(name) is not None
        return self.production_site(verb, name) is not None

    def request(self, verb, name):
        if verb == "build":
            selection = self.build_site(name)
            if not selection:
                self.failures.append((verb, name, "no_eligible_site_or_budget"))
                return
            worker, operation, target = selection
            if operation == "renew":
                self.send(worker, "renew", target)
                self.renewing.add(target)
            else:
                self.send(worker, "build", point=target, item=name)
                for cell in self.gov.grid.footprint(target, self.types[name].dimensions):
                    self.gov.grid.solid[cell] = -1
                self.items[name] += 1
            self.pay(self.types[name])
        else:
            building = self.production_site(verb, name)
            if not building:
                self.failures.append((verb, name, "no_eligible_queue_or_budget"))
                return
            self.send(building, verb, item=name)
            item = self.techs[name] if verb == "research" else self.types[name]
            if verb == "train":
                self.used += item.pop
            self.items[name] += 1
            self.pay(item)
        self.ranked_sites.clear()

    def send(self, unit, *args, **kwargs):
        result = super().send(unit, *args, **kwargs)
        if result:
            self.ranked_sites.clear()
        return result
