"""Costs, escrow and actor-specific orders. Amount fields follow native F/W/S/G order."""
from __future__ import annotations

from math import dist, floor

from ..rules import prerequisites, producers
from .budget import queue_limit
from .host_catalog import RESEARCH, RES, STOCK
from .host_accounting import Journal, debit
from .host_placement import Placement
from .host_walls import Walls, GATES, SEGMENTS
from .language import ScriptError
from .register_ops import math32


class Economy(Placement, Walls):
    facts = {
        "can-build-wall": 2, "can-build-gate": 1,
        **{name: 1 for verb in ("train", "build", "research") for name in
           (f"can-{verb}", f"can-{verb}-with-escrow")},
        **{f"up-can-{verb}": 3 for verb in ("train", "build", "research")},
        "can-afford-unit": 1, "can-afford-building": 1, "can-afford-research": 1,
        "unit-available": 1, "building-available": 1, "research-available": 1,
        "research-completed": 1, "up-research-status": 4, "up-train-site-ready": 2,
        "can-buy-commodity": 1, "can-sell-commodity": 1,
        "escrow-amount": 3, "up-can-build-line": 4,
    }
    actions = {
        "build-forward": 1, "build-wall": 2, "build-gate": 1,
        "up-setup-cost-data": 2, "up-reset-cost-data": 1, "up-add-object-cost": 4,
        "up-add-research-cost": 4, "up-modify-escrow": 3, "up-release-escrow": 0,
        "release-escrow": 1, "set-escrow-percentage": 2, "train": 1, "build": 1,
        "research": 1, "up-train": 3, "up-build": 4, "up-research": 3,
        "up-build-line": 4, "up-buy-commodity": 4, "up-sell-commodity": 4,
        "buy-commodity": 1, "sell-commodity": 1,
    }

    def prepare_economy(self, f):
        self.escrow = self.mem.setdefault("escrow", [0]*4)
        self.rates = self.mem.setdefault("escrow_rates", [0]*4)
        self.prepare_walls()
        self.occupied = set()
        for u in (*self.view.own, *self.view.visible):
            if getattr(u, "inside", False):
                continue
            spec = self.bank.public_types[u.kind]
            if spec.footprint:
                self.occupied.update(self.grid.footprint(u.pos, spec.dimensions))
            else:
                self.occupied.add((floor(u.pos[0]), floor(u.pos[1])))
        self.occupied.update((floor(x), floor(y)) for _, _, (x, y), n, *_ in self.view.resources if n)
        self.occupied.update(self.bank.remembered_site_cells(self.bank.public_types))
        prior = self.mem.get("remaining", self.view.stock)
        for i, amount in enumerate(self.view.stock):
            gained = max(0, amount - prior[i])
            if gained and self.rates[i]:
                f.approximate("escrow:net-receipts")
            self.escrow[i] = min(amount, self.escrow[i] + gained*self.rates[i]//100)

        self.journal = Journal(self.escrow)

    def quoted_stock(self):
        """Stock after purchases. A builder on the road only limits free spending."""
        return tuple(v+c for v, c in zip(self.bank.budget, self.held_cost))

    def book_purchase(self, actor, spec, use):
        cap = self.quoted_stock() if use else None
        self.journal.purchase(self.bank.sent[actor], spec.cost, cap)
        if use:
            self.escrow[:] = [min(v, e) for v, e in zip(cap, self.escrow)]

    def free(self):
        return [max(0, v - e) for v, e in zip(self.bank.budget, self.escrow)]

    def unit_code(self, f, tag, raw, tech=False):
        word = f.resolve(raw)
        if tag == "c:" and tech and word in RESEARCH:
            return RESEARCH[word]
        return f.value(tag, raw)

    def item_name(self, f, code, tech=False):
        if tech:
            name = self.catalog.techs.get(code)
        else:
            if code == 621:
                code = 109
            choices = self.catalog.lines.get(code, (code,))
            if code == -291:
                # Counting a line uses all bound ranks. A purchase/quote uses
                # only the highest rank available to this seat, before cost or
                # producer checks. An expensive rank must not silently downgrade.
                for rank in reversed(choices):
                    key = self.catalog.objects.get(rank)
                    current = self.bank.aliases.get(key, key)
                    spec = self.bank.types.get(current)
                    if spec is not None and self.available(spec):
                        return current
            name = self.catalog.objects.get(choices[0])
            if name:
                name = self.bank.aliases.get(name, name)
        if name not in (self.bank.techs if tech else self.bank.types):
            f.approximate(f"unavailable:{'tech' if tech else 'object'}:{code}")
            return None
        return name

    def research_status(self, name):
        b = self.bank
        if name is None or name in b.disabled:
            return -1
        item = b.techs[name]
        if name in b.complete or item.new_age and self.view.age >= item.new_age:
            return 3
        if b.items[name]:
            return 2 if any(u.queue and u.queue[0] == name for u in self.view.own) else 4
        return int(self.available(item) and any(b.ready[k] for k in producers(item, b.aliases)))

    def available(self, spec):
        b = self.bank
        return bool(spec.age <= self.view.age and spec.name not in b.disabled
                    and spec.name not in b.aliases and prerequisites(spec, b.complete, b.aliases))

    def cost(self, f, op, a):
        if op in ("up-reset-cost-data", "up-setup-cost-data"):
            base = f.key(a[-1])
            if op == "up-setup-cost-data":
                self.mem["cost"] = base
                if not f.num(a[0]):
                    return
            for i in range(4):
                f.put(base+i, 0)
            return
        if "cost" not in self.mem:
            raise ScriptError("cost goals not configured")
        base = self.mem["cost"]
        tech = op == "up-add-research-cost"
        code = self.unit_code(f, *a[:2], tech=tech)
        name = self.item_name(f, code, tech)
        multiple = f.value(*a[2:])
        if name:
            spec = (self.bank.techs if tech else self.bank.types)[name]
            for i, which in enumerate(STOCK):
                f.put(base+i, f.get(base+i)+multiple*spec.cost[which])

    def escrow_op(self, f, op, a):
        if op == "up-release-escrow":
            for i in range(4):
                self.journal.change(i, "=", 0, self.bank.budget[i])
            self.escrow[:] = [0]*4
            return True
        index = f.num(a[0])
        if index not in range(4):
            raise ScriptError("invalid escrow resource")
        i = STOCK[index]
        if op == "escrow-amount":
            return f.test(self.escrow[i], *a[1:])
        if op == "set-escrow-percentage":
            self.rates[i] = max(0, min(100, f.num(a[1])))
        elif op == "release-escrow":
            self.journal.change(i, "=", 0, self.bank.budget[i])
            self.escrow[i] = 0
        else:
            sign, amount = a[1].split(":")[-1], f.value(*a[1:])
            value = math32(self.escrow[i], sign, amount)
            limit = self.quoted_stock()[i]
            self.journal.change(i, sign, amount, limit)
            self.escrow[i] = max(0, min(limit, value))
        return True

    def producer(self, spec, tech, actor=None):
        b = self.bank
        limit = queue_limit(b.sn, tech)
        sites = (u for kind in producers(spec, b.aliases) for u in b.by_type[kind])
        return min((u for u in sites if u.finished and not u.inside and u.id not in b.sent
                    and len(u.queue) < limit and (actor is None or u.id == actor)),
                   key=lambda u: (len(u.queue), u.id), default=None)

    def buildable_tile(self, spec, point):
        if not self.grid.contains(point):
            return None
        b = self.bank
        if not spec.footprint or not b.affordable(spec):
            return None
        point = tuple(floor(v) + .5*(n%2) for v, n in zip(point, spec.dimensions))
        cells = b.gov.grid.footprint(point, spec.dimensions)
        if self.walled:
            code = self.catalog.ids.get(spec.name)
            if not self.scheduled_cells.isdisjoint(cells):
                return None
            if code in GATES and len(cells) == 4 and self.gate_slots.issuperset(cells):
                return point
            if code not in SEGMENTS and code not in GATES and not b.wall_clearance.isdisjoint(cells):
                return None
        if any((x, y) in self.occupied or (x, y) in b.gov.grid.solid
               or not b.gov.grid.buildable(x, y, spec.medium) for x, y in cells):
            return None
        return point

    def exact_farm_site(self, f, spec, point):
        """A line request can reuse only the footprint it actually names."""
        if (not self.site_renewal or spec.name != "farm" or not self.spent_sites
                or not self.grid.contains(point) or not self.bank.affordable(spec)):
            return None
        center = tuple(floor(v) + .5*(n%2) for v, n in zip(point, spec.dimensions))
        for site in self.spent_sites:
            if site.pos == center and self.unreserved_farm(site):
                f.approximate("farm:renew-exact-site-v1")
                return site
        return None

    def placement(self, f, spec, point):
        site = self.exact_farm_site(f, spec, point) if f.op == "up-build-line" else None
        point = site.pos if site is not None else self.buildable_tile(spec, point)
        if point is None:
            return None
        b = self.bank
        workers = [u for u in b.workers if u.id not in b.sent and u.finished
                   and (not u.cargo or u.order.verb in ("gather", "idle"))
                   and dist(u.pos, point) <= b.types[u.kind].sight]
        if not workers:
            return None
        worker = b.builder([u for u in workers if not u.cargo] or workers, point)
        if site is not None:
            return worker, "renew", site.id
        return worker, "build", point

    def denied(self, item, name, verb, actor, point, affordable):
        """First failing constraint on an actual request, not a speculative fact."""
        b = self.bank
        if item is None:
            return "unknown_profile_item"
        if name in b.disabled:
            return "disabled"
        if name in b.aliases:
            return "replaced"
        if item.age > self.view.age:
            return "age_required"
        if not prerequisites(item, b.complete, b.aliases):
            return "missing_prerequisite"
        if verb == "research":
            if name in b.complete or item.new_age and self.view.age >= item.new_age:
                return "already_researched"
            if b.items[name]:
                return "already_queued"
        if not affordable:
            if all(n <= v for n, v in zip(item.cost, b.budget)):
                return "reserved_in_escrow"
            return "insufficient_resources"
        if verb == "build":
            if not any(u.finished and u.id not in b.sent and (not u.cargo or u.order.verb in ("gather", "idle"))
                       for u in b.workers):
                return "no_available_builder"
            return "specified_site_unavailable" if point is not None else "no_build_site"
        if verb == "train":
            if item.footprint:
                return "not_trainable"
            if b.used + item.pop > self.view.limit:
                return "population_cap" if b.used + item.pop > b.cap else "housing_required"
        sites = [u for kind in producers(item, b.aliases) for u in b.by_type[kind]
                 if u.finished and not u.inside and (actor is None or u.id == actor)]
        if not sites:
            return "missing_producer"
        if all(u.id in b.sent for u in sites):
            return "producer_already_reserved"
        return "producer_queue_busy"

    def local_wood_builders(self, f, point):
        """An empty-handed worker elsewhere must not hide all workers near the wood."""
        b = self.bank
        candidates = [u for u in b.workers if u.finished and u.id not in b.sent
                      and u.cargo and u.cargo_kind == "wood" and u.order.verb in ("gather", "idle")
                      and dist(u.pos, point) <= b.types[u.kind].sight]
        if candidates:
            f.approximate("placement:local-wood-builder")
        return candidates

    def request(self, f, verb, code, *, use=False, actor=None, point=None, check=False, mode=0):
        """One reservation for one actual site. Never redirect a named actor."""
        b = self.bank
        self.sync(f)
        tech = verb == "research"
        name = self.item_name(f, code, tech)
        item = (b.techs if tech else b.types).get(name)
        affordable = item and all(n <= v for n, v in zip(item.cost, b.budget if use else self.free()))
        success = False
        who = None
        if affordable and b.affordable(item):
            if verb == "build":
                if mode:
                    point = self.zone_site(f, item, mode)
                    if point is None:
                        b.failures.append((verb, name, "no_managed_site"))
                        f.event("order", verb=verb, item=code, reserved=False, actor=-1)
                        return False
                if point is not None:
                    site = self.placement(f, item, point)
                elif actor is None and not check and b.book.get("script_lumber_builders", False):
                    site = b.build_site(name, carrying=True, local_wood=lambda pos: self.local_wood_builders(f, pos))
                else:
                    site = b.build_site(name, carrying=True)
                if site and (actor is None or site[0].id == actor):
                    who = site[0]
                    if not check:
                        b.ranked_sites[name] = site
                        b.request(verb, name)
                    success = True
                elif not check and point is not None and actor is None:
                    worker = self.approach_site(f, item, point, use)
                    if worker:
                        return True
            elif (self.research_status(name) == 1 if tech else
                  not item.footprint and b.used + item.pop <= self.view.limit):
                who = self.producer(item, tech, actor)
                if who is not None:
                    success = True
                    if not check:
                        b.send(who, verb, item=name)
                        b.items[name] += 1
                        if not tech:
                            b.used += item.pop
                        b.pay(item)
        if not check:
            if not success:
                reason = self.denied(item, name, verb, actor, point, affordable)
                # This only refines the failed request's diagnostic. Preserve
                # item_name's strict refusal and approximation accounting.
                if (verb == "train" and item is None and self.catalog.inventory is not None
                        and self.catalog.inventory.classify(code, self.view) == "off-tree"):
                    reason = "unit_off_tree"
                b.failures.append((verb, name or str(code), reason))
            else:
                self.book_purchase(who.id, item, use)
            f.event("order", verb=verb, item=code, reserved=success,
                    actor=self.handle(who) if who else -1)
        return success

    def market(self, f, op, a):
        dynamic = op.startswith("up-")
        i = f.value(*a[:2]) if dynamic else f.num(a[0])
        if i == 3 and op.startswith("can-"):
            # Gold is the payment medium. A gold commodity probe cannot
            # authorize an exchange, even when a market exists.
            f.approximate("market:gold-commodity-probe")
            return False
        if i not in range(3):
            raise ScriptError(f"invalid commodity resource {i}")
        q = next((x for x in getattr(self.view, "quotes", ()) if x.item == RES[i]), None)
        b = self.bank
        market = next((u for u in b.by_type["market"] if u.finished and u.id not in b.sent), None)
        buy = "buy" in op
        if not q or not market:
            if market and not q:
                f.approximate("market:trading-disabled")
            if not op.startswith("can-"):
                b.failures.append((op, RES[i], "no_available_exchange"))
            return False
        resource, cost = (2, q.buy) if buy else (STOCK[i], q.lot)
        if self.free()[resource] < cost:
            return False
        if not op.startswith("can-"):
            if dynamic and f.value(*a[2:]) != q.lot:
                raise ScriptError("only single-lot trades are supported")
            if b.send(market, "buy" if buy else "sell", item=q.item):
                b.budget[resource] -= cost
                self.journal.purchase(b.sent[market.id], debit(resource, cost))
        return True

    def execute(self, f, op, a):
        if op in ("can-build-wall", "can-build-gate", "build-wall", "build-gate"):
            return self.wall_order(f, op, a)
        if op.endswith("-commodity"):
            return self.market(f, op, a)
        if "cost" in op:
            self.cost(f, op, a)
            return True
        if "escrow" in op and not op.startswith("can-"):
            return self.escrow_op(f, op, a)
        if op in ("unit-available", "building-available", "can-afford-unit", "can-train"):
            token = f.resolve(a[0])
            if token.endswith("-line") and token not in self.constants:
                f.approximate(f"unavailable:line:{token}")
                return False
        if op == "up-research-status":
            code = self.unit_code(f, *a[:2], tech=True)
            return f.test(self.research_status(self.item_name(f, code, True)), *a[2:])
        tech = "research" in op
        code = self.unit_code(f, *(a[-2:] if op.startswith("up-") else ("c:", a[-1])), tech=tech)
        if (tech and op in ("can-research", "can-research-with-escrow", "up-can-research",
                            "research-available", "research-completed")
                and self.catalog.techs.get(code) not in self.bank.techs
                and self.view.age < self.catalog.research_gates.get(code, 0)):
            f.state.counters[f"inventory/research-before-age/{code}"] += 1
            return False
        if op.startswith("can-afford") or op.endswith(("-available", "-completed", "-site-ready")):
            name = self.item_name(f, code, tech)
            if not name:
                return False
            spec = (self.bank.techs if tech else self.bank.types)[name]
            if op.startswith("can-afford"):
                return all(v >= cost for v, cost in zip(self.free(), spec.cost))
            if op == "up-train-site-ready":
                self.sync(f)
                return self.producer(spec, False) is not None
            if tech:
                return self.research_status(name) == (1 if op.endswith("available") else 3)
            return self.available(spec)
        verb = "research" if tech else "train" if "train" in op else "build"
        use = op.endswith("with-escrow")
        point = None
        mode = 1 if op == "build-forward" else 0
        if op == "up-can-build-line":
            escrow = f.num(a[0])
            use = bool(escrow and f.get(escrow) == 0)
            point = self.point(f, a[1])
        elif op == "up-build-line":
            point = self.point(f, a[0])
            if point != self.point(f, a[1]):
                raise ScriptError("multiple foundations in one line not supported")
        elif op.startswith("up-"):
            escrow = f.num(a[-3])
            use = bool(escrow and f.get(escrow) == 0)
            if op == "up-build":
                mode = f.num(a[0])
                if mode not in range(4):
                    raise ScriptError(f"unknown placement type {mode}")
        if verb == "build" and op in Economy.facts:
            # can-build checks the tech tree and spendable stock, not free
            # builders or a prospective site. Only the line form has a tile.
            name = self.item_name(f, code)
            if name is None:
                return False
            spec = self.bank.types[name]
            stock = self.bank.budget if use else self.free()
            return bool(spec.footprint and self.available(spec)
                        and all(v >= cost for v, cost in zip(stock, spec.cost))
                        and (point is None or self.exact_farm_site(f, spec, point) is not None
                             or self.buildable_tile(spec, point) is not None))
        ok = self.request(f, verb, code, use=use, point=point, check=op in Economy.facts, mode=mode)
        return ok if op in Economy.facts else True
