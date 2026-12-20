"""Replaceable example macro policy. Only reads the public map and its seat's View."""
from __future__ import annotations

from collections import Counter, defaultdict
from math import dist, floor
from .map import Grid, CARDINAL
from .model import Order
from .rules import RESOURCES


class Governor:
    def __init__(self, terrain, rules, book, name, home, opponents, cap, facing=1):
        self.facing = facing
        self.grid = Grid(terrain)
        self.rules, self.book, self.name = rules, book, name
        self.home, self.opponents, self.cap = home, tuple(opponents), cap
        self.config = book["plans"][name]
        self.shore = next((i for i, row in enumerate(terrain) if "~" in row), None)

    def __call__(self, view):
        return Decisions(self, view).orders()


class Decisions:
    """Single-observation budget. One action per actor, and no free items."""

    def __init__(self, gov, view):
        self.gov, self.view = gov, view
        self.plan, self.book = gov.config, gov.book
        self.opts = self.book["tactics"]
        self.types, self.techs = gov.rules.types, gov.rules.techs
        self.age = min(view.age, len(self.book["labor"])) - 1
        self.budget = list(view.stock)
        self.by_type = defaultdict(list)
        self.complete = set(view.techs)
        self.used = view.pop
        self.items = Counter()
        self.sent = {}
        self.enemies = [v for v in view.visible if v.owner not in view.allies]
        self.land = []
        self.ships = []
        self.nodes = defaultdict(list)
        for u in view.own:
            self.by_type[u.kind].append(u)
            if u.finished:
                self.complete.add(u.kind)
            self.items[u.kind] += 1
            for name in u.queue:
                self.items[name] += 1
                if name in self.types:
                    self.used += self.types[name].pop
            spec = self.types[u.kind]
            if not spec.gathers and not u.inside and spec.speed and spec.attack:
                (self.land if spec.medium == "land" else self.ships).append(u)
        for node in view.resources:
            if node[3]:
                self.nodes[node[4], node[1]].append(node)
        for values in self.nodes.values():
            values.sort(key=lambda node: dist(node[2], gov.home))
        self.workers = [
            u
            for u in self.by_type[self.book["worker"]]
            if not u.inside and u.order.verb not in ("finish", "board")
        ]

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
            and set(item.requires) <= self.complete
            and all(have >= need for have, need in zip(self.budget, item.cost))
        )

    def pay(self, item):
        self.budget = [v - n for v, n in zip(self.budget, item.cost)]

    def queue(self, name):
        tech = name in self.techs
        s = self.techs[name] if tech else self.types[name]
        if tech and (name in self.complete or self.items[name]):
            return False
        if not self.affordable(s) or (not tech and self.used + s.pop > self.view.limit):
            return False
        for u in self.by_type[s.producer]:
            if u.finished and not u.queue and self.send(u, "research" if tech else "train", item=name):
                self.pay(s)
                if not tech:
                    self.used += s.pop
                self.items[name] += 1
                return True
        return False

    def site(self, name, center):
        """Leave at least a one-tile aisle between buildings when possible."""
        grid, spec = self.gov.grid, self.types[name]
        width = spec.footprint
        occupied = set()
        margin = set()
        for u in (*self.view.own, *self.view.visible):
            block = self.types[u.kind].footprint
            if block:
                cells = grid.footprint(u.pos, block)
                occupied.update(cells)
                margin.update((x + dx, y + dy) for x, y in cells for dx, dy in CARDINAL)
            else:
                occupied.add((floor(u.pos[0]), floor(u.pos[1])))
        occupied.update((floor(x), floor(y)) for _, _, (x, y), n, *_ in self.view.resources if n)
        cx, cy = center
        candidates = []
        shift = width % 2 / 2
        r = 12 if name == self.book["field"] else 8
        origin = floor(cx * self.gov.facing)
        for i in range(origin - r, origin + r + 1):
            for j in range(floor(cy) - r, floor(cy) + r + 1):
                p = (i + shift) * self.gov.facing, j + shift
                cells = grid.footprint(p, width)
                if not occupied.isdisjoint(cells) or not all(
                    grid.open(x, y, spec.medium) for x, y in cells
                ):
                    continue
                if spec.medium == "water" and not any(
                    grid.open(x + dx, y + dy, "land") for x, y in cells for dx, dy in CARDINAL
                ):
                    continue
                if any(
                    dist(p, e.pos) < self.opts["danger"]
                    and self.types[e.kind].attack
                    and not self.types[e.kind].gathers
                    for e in self.enemies
                ):
                    continue
                score = dist(p, center) + (0 if margin.isdisjoint(cells) else 6)
                candidates.append((score, p))
        if not candidates:
            return None, set()
        return min(candidates, key=lambda pair: pair[0])[1], occupied

    def build(self):
        base, house = self.book["base"], self.book["house"]
        available = [u for u in self.workers if u.id not in self.sent]
        if not available:
            return
        working = {u.order.target for u in self.view.own if u.order.verb == "finish"}
        pending = [u for u in self.view.own if not u.finished]
        for f in pending:
            if f.id not in working:
                self.send(min(available, key=lambda u: dist(u.pos, f.pos)), "finish", f.id)
                return
        if len(pending) >= max(1, len(available) // 8):
            return
        home = self.gov.home
        shore = self.gov.shore
        choices = []
        capacity = self.view.limit + sum(self.types[u.kind].housing for u in pending)
        if capacity < self.gov.cap and capacity - self.used <= max(1, self.view.age):
            choices.append((house, home))
        if not self.items[base]:
            choices.append((base, home))
        for name in self.book["develop"][self.age]:
            if not self.items[name]:
                choices.append((name, home))
        if shore and not self.items[self.book["port"]]:
            choices.append((self.book["port"], (home[0], shore + 1.5)))
        if sum(n[3] for n in self.nodes["land", "food"]) < 170:
            choices.append((self.book["field"], home))
        # Expand when the working patch moves beyond the previous drop-offs.
        for kind, depot in self.book["depots"].items():
            nodes = self.nodes["land", kind]
            if not nodes or nodes[0][3] < self.opts["min_remaining"]:
                continue
            node = nodes[0][2]
            if self.items[depot] and all(
                dist(u.pos, node) >= self.opts["camp_distance"] for u in self.by_type[depot]
            ):
                choices.append((depot, node))
        producers = Counter(self.types[name].producer for name in self.plan["army"][self.age])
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
            s = self.types[name]
            if not self.affordable(s):
                continue
            if name in self.book["depots"].values() and desired == home:
                for kind in s.accepts:
                    if self.nodes["land", kind]:
                        desired = self.nodes["land", kind][0][2]
                        break
            p, occupied = self.site(name, desired)
            if not p:
                continue
            u = min(available, key=lambda worker: (dist(worker.pos, p), worker.cargo, worker.id))
            if dist(u.pos, p) <= self.types[u.kind].sight:
                self.send(u, "build", point=p, item=name)
                self.pay(s)
            else:
                approach = self.gov.grid.around(
                    p, self.types[u.kind].sight, "land", occupied, self.gov.facing
                )
                if not approach:
                    continue
                self.send(u, "move", point=min(approach, key=lambda q: dist(q, u.pos)))
            break

    def gather(self):
        weights = self.book["labor"][self.age]
        goods = {k: v for k, v in zip(RESOURCES, weights) if v and self.nodes["land", k]}
        if goods:
            quota = Counter()
            for _ in self.workers:
                kind = max(goods, key=lambda k: goods[k] / (quota[k] + 1))
                quota[kind] += 1
            idle = []
            # Keep the current assignment when possible instead of reshuffling every worker.
            for u in self.workers:
                if u.id in self.sent:
                    continue
                current = next(
                    (
                        k
                        for k in goods
                        if u.order.verb == "gather" and u.order.target == self.nodes["land", k][0][0]
                    ),
                    None,
                )
                if current and quota[current]:
                    quota[current] -= 1
                else:
                    idle.append(u)
            for u in idle:
                k = max(goods, key=lambda name: quota[name])
                quota[k] -= 1
                self.send(u, "gather", self.nodes["land", k][0][0])
        for u in self.by_type[self.book["fisher"]]:
            if self.nodes["water", "food"]:
                self.send(u, "gather", self.nodes["water", "food"][0][0])

    def produce(self):
        worker, fisher = self.book["worker"], self.book["fisher"]
        age = self.age
        if self.items[worker] < self.plan["workers"][age]:
            self.queue(worker)
        if self.items[fisher] < self.plan["fish"] and self.gov.shore:
            self.queue(fisher)
        promotion = next((t for t in self.techs.values() if t.new_age == self.view.age + 1), None)
        ready = self.items[worker] >= self.plan["workers"][age]
        if promotion and ready and not self.items[promotion.name]:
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
            if not names or len(units) >= limit:
                continue
            weights = Counter(names)
            for name in sorted(weights, key=lambda n: self.items[n] / weights[n]):
                if self.types[name].group == "siege" and self.items[name] >= self.opts["siege_cap"]:
                    continue
                if self.queue(name):
                    break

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
            for u in group:
                s = self.types[u.kind]
                sea = s.medium == "water"
                opponents = [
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
                    point = (x + dx, self.gov.shore + 4.5) if sea else (x + dx, y + dy)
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
