"""Player-relative facts. Foreign queries are restricted to observable evidence."""
from __future__ import annotations

from collections import Counter
from math import dist

from .host_catalog import RES, STOCK
from .host_points import rounded
from .host_scenario import civ_name
from .host_search import _POOL_LIMIT
from .language import ScriptError
from .register_ops import compare

# Only node shapes represented by the host. Resource selectors 0..3 in
# up-gaia-type-count are not object IDs for cc-players-unit-type-count.
_GAIA_LAND = frozenset((66, 932, 102, 908, 349, 915, 59, 907, 65, 909, 48, 910, 594, 958))
_GAIA_FISH = frozenset((53, 905, 933))

_KEYS = (
    "game-time population-cap population-headroom housing-headroom idle-farm-count "
    "food-amount wood-amount stone-amount gold-amount escrow-amount commodity-buying-price "
    "commodity-selling-price dropsite-min-distance soldier-count attack-soldier-count "
    "defend-soldier-count warboat-count attack-warboat-count defend-warboat-count current-age "
    "current-score civilization player-number player-in-game unit-count unit-type-count "
    "unit-type-count-total building-count building-type-count building-type-count-total "
    "population military-population civilian-population random-number resource-amount "
    "player-distance allied-goal allied-sn resource-percent enemy-buildings-in-town "
    "enemy-units-in-town enemy-villagers-in-town players-in-game defender-count "
    "building-type-in-town unit-type-in-town villager-type-in-town gaia-type-count "
    "gaia-type-count-total cc-gaia-type-count current-age-time timer-status players-tribute "
    "players-tribute-memory treaty-time battle-royale-time idle-pasture-count"
).split()
KEYS = {s: i for i, s in enumerate(_KEYS)}
_GET = {"up-get-fact": 3, "up-get-focus-fact": 3, "up-get-target-fact": 3,
        "up-get-player-fact": 4, "up-get-fact-max": 4, "up-get-fact-min": 4,
        "up-get-fact-sum": 4}
_SIMPLE = (1, 2, 3, 4, 5, 6, 7, 8, 13, 14, 15, 16, 17, 18, 19, 20, 24, 27, 30, 31, 32, 50)
_PARAMS = (10, 11, 12, 25, 26, 28, 29)
_GROUPS = {101: "ally", 102: "computer", 103: "computer-ally", 104: "computer-enemy",
           105: "computer-neutral", 106: "enemy", 107: "human", 108: "human-ally",
           109: "human-enemy", 110: "human-neutral", 111: "neutral", 201: "ally",
           202: "computer", 203: "enemy", 204: "human", 205: "neutral"}


class Facts:
    facts = {
        **_GET, **{_KEYS[k]: 2 for k in _SIMPLE}, **{_KEYS[k]: 3 for k in _PARAMS},
        **{"players-"+_KEYS[k]: 3 for k in _SIMPLE},
        **{"players-"+_KEYS[k]: 4 for k in _PARAMS},
        **{"cc-players-"+_KEYS[k]: 4 for k in (25, 28)},
        **{"up-"+_KEYS[k]: 4 for k in (44, 45, 46, 47, 48)},
        **{"up-"+_KEYS[k]: 2 for k in (39, 40, 41)},
        "up-object-type-count": 4, "up-object-type-count-total": 4, "up-pending-objects": 4,
        "unit-count-total": 2, "building-count-total": 2, "up-resource-amount": 3, "up-resource-percent": 3,
        "up-remaining-boar-amount": 2, "up-idle-unit-count": 3, "resource-found": 1, "enemy-buildings-in-town": 0,
        "enemy-units-in-town": 0, "player-valid": 1, "player-in-game": 1, "player-resigned": 1,
        "player-human": 1, "player-computer": 1, "stance-toward": 2, "players-stance": 2,
        "players-civ": 2, "civ-selected": 1, "up-players-in-game": 3, "starting-age": 2,
    }
    actions = {**_GET, "up-find-player": 3, "up-find-next-player": 3, "up-update-targets": 0}

    def stance(self, who):
        if who not in self.view.allies:
            return 3
        r = getattr(self.view, "relations", None)
        return 1 if r and who in dict(r.truces) else 0

    def focus_zero_status(self, f, op):
        # Build 188329, measured only for an explicitly written focus.
        # No player record, target, Gaia identity or group is supplied here.
        if op in ("player-valid", "player-in-game") and self.bank.book.get("script_focus_zero_status"):
            f.approximate("player:focus-zero-status")
            return True
        if op == "player-valid" and self.focus_zero_valid:
            f.approximate("player:focus-zero-valid")
            return True
        return False

    def players(self, f, code):
        """Return simulation owner IDs. A number can name a seat, a group or a reference."""
        if code in (-206, -207):
            code = f.sn.get(251 if code == -206 else 249, -1)
        if code in self.seat.players:
            return [self.seat.players[code]]
        if code in (-201,):
            return [self.view.owner]
        group = _GROUPS.get(abs(code))
        if not group:
            return []
        labels = group.split("-")
        found = []
        for number, p in sorted(self.seat.players.items()):
            if p == self.view.owner or p not in self.scan.active:
                continue
            traits = {"human" if p in self.seat.humans else "computer",
                      {0: "ally", 1: "neutral", 3: "enemy"}[self.stance(p)]}
            if traits.issuperset(labels):
                found.append(p)
        if 101 <= code <= 111:
            return [self.mem.get("this", {}).get(code)] if self.mem.get("this", {}).get(code) in found else []
        return found

    def owners(self, f, code, test):
        targets = self.players(f, code)
        if 201 <= code <= 205:
            return bool(targets) and all(test(p) for p in targets)
        for p in targets:
            if test(p):
                if -111 <= code <= -101:
                    self.mem.setdefault("this", {})[-code] = p
                return True
        return False

    def nearest(self, f, owner):
        if owner == self.view.owner:
            return self.seat.home
        units = [u for u in (*self.view.visible, *self.view.memory) if u.owner == owner]
        if not units:
            return None
        return min(units, key=lambda u: (u.kind != "town_center", dist(u.pos, self.seat.home))).pos

    def find_player(self, f, op, a):
        stance, method, dest = map(f.num, a)
        ids = [p for n, p in sorted(self.seat.players.items())
               if p in self.scan.active and p != self.view.owner and self.stance(p) == stance]
        if method == 0:
            f.approximate("player:visible-threat")
            ids = [p for p in ids if any(u.owner == p for u in self.bank.enemies)]
        elif method == 1:
            f.state.random.shuffle(ids)
        elif method == 2:
            ids.sort(key=lambda p: dist(self.nearest(f, p), self.seat.home)
                     if self.nearest(f, p) else float("inf"))
        elif method != 3:
            raise ScriptError(f"unknown player search method {method}")
        if op == "up-find-next-player" and self.seat.players.get(f.get(dest)) in ids:
            ids = ids[ids.index(self.seat.players[f.get(dest)])+1:]
        f.put(dest, self.seat.ids[ids[0]] if ids else -1)

    def names_for(self, f, code):
        if code == 621:
            return ("town_center",)
        if 973 <= code <= 984:
            return ("villager",)
        if code == -1:
            return tuple(self.bank.types)
        names = self._type_names(code)
        if not names:
            f.approximate(f"unavailable:object:{code}")
        return names

    def _type_names(self, code):
        names = self._names.get(code)
        if names is None:
            names = tuple(dict.fromkeys(self.catalog.objects[k] for k in self.catalog.object_ids(code)))
            self._names[code] = names
        return names

    def matches(self, f, u, code):
        if u.kind not in self.names_for(f, code):
            return False
        if code == 621:
            return not u.finished
        if code in range(973, 985):
            if code == 984:
                return True
            order = getattr(u, "order", None)
            if not order:
                return False
            if code in (982, 983):
                return order.verb in (("build", "finish") if code == 982 else ("repair",))
            node = self.supply.get(order.target) if order.verb == "gather" else None
            if node is None:
                return False
            if 978 <= code <= 981:
                return node.resource(code-978)
            if not node.source and node.kind == "food":
                f.approximate("labor:food-subtype")
            return node.worker(code)
        return True

    def absent_local(self, f, code, owner):
        if owner != self.view.owner or getattr(self.catalog, "inventory", None) is None:
            return False
        why = self.catalog.inventory.classify(code, self.view)
        if why is None:
            return False
        if why == "unmodeled":
            f.approximate(f"unavailable:object:{code}")
        f.state.counters[f"inventory/{why}/{code}"] += 1
        return True

    def _candidates(self, f, code, owner):
        """Narrow by immutable kinds only. Reapply matches and live filters."""
        if not f._fast or code in (-1, 621) or 973 <= code <= 984:
            return self.units(owner)
        key = owner, code
        pool = self._unit_pools.get(key)
        if pool is None:
            units = self.units(owner)
            if not units:
                return ()
            names = self._type_names(code)
            if not names:
                # Each object can contribute a separate diagnostic.
                return units
            pool = tuple(u for u in units if u.kind in names)
            if len(self._unit_pools) < _POOL_LIMIT:
                self._unit_pools[key] = pool
        return pool

    def search_objects(self, f, code, player):
        """Living herds can move, but never contribute to the army or population."""
        if self.absent_local(f, code, player):
            return []
        if not self.has_livestock or code not in (-1, 594, 958):
            return [u for u in self._candidates(f, code, player) if self.matches(f, u, code)]
        actors = list(self.units(player)) if code == -1 else []
        actors.extend(n for n in self.nodes if n.live and n.owner == player)
        return actors

    def gaia_comparison(self, f, code, spec, operand):
        """Prove a fog-independent comparison from the acting seat alone.

        A live, currently visible resource gives a lower bound. A remembered
        resource may have been depleted or captured. Never treat an unknown
        total as the count discovered so far. Water and shallows are public.
        """
        if not hasattr(self, "_gaia_bounds"):
            self._gaia_bounds = {}
        if code not in self._gaia_bounds:
            if code in _GAIA_FISH:
                # Generic fish nodes do not distinguish the two native classes.
                # On dry terrain even one such node is physically impossible.
                minimum = 0
                exact = not any("~" in row or "=" in row for row in self.grid.rows)
            else:
                # A generic food tile is not evidence of berries. In a
                # wildlife view even prey can share the livestock transport
                # representation. Do not infer a sheep ID or species from it.
                wild = {row[0] for row in getattr(self.view, "wildlife", ())}
                minimum = sum(not n.owner and n.live is not False and code in n.shape
                              and n.id not in wild and (n.kind != "food" or n.source in (
                                  "berry", "sheep", "herd", "deer", "boar"))
                              and (code != 594 or n.source == "sheep")
                              for n in self.nodes)
                # A sufficient (not necessary) certificate. The sight disc of
                # one finished unit contains the entire public map rectangle.
                # Omit mobile/food species whose identity may be ambiguous.
                exact = code in (66, 932, 102, 908, 349, 915) and any(
                    u.finished and not u.inside and
                    max(u.pos[0], self.grid.width-u.pos[0])**2
                    + max(u.pos[1], self.grid.height-u.pos[1])**2 < self.bank.types[u.kind].sight**2
                    for u in self.view.own)
            maximum = self.gaia_limits.get(code)
            if maximum is not None and minimum > maximum:
                raise ScriptError("visible Gaia count exceeds opening bound")
            self._gaia_bounds[code] = minimum, minimum if exact else maximum
        minimum, maximum = self._gaia_bounds[code]
        op, rhs = spec.split(":")[-1], f.value(spec, operand)
        result = compare(minimum, op, rhs)
        # Equal results at the endpoints are insufficient for == and !=
        # when the operand lies inside a non-singleton interval.
        if minimum == maximum:
            f.state.counters["gaia/exact"] += 1
            return result
        if minimum > rhs or minimum == rhs and op in ("<", ">="):
            f.state.counters["gaia/lower-bound"] += 1
            return result
        if maximum is not None and (maximum < rhs or maximum == rhs and op in (">", "<=")):
            f.state.counters["gaia/upper-bound"] += 1
            return result
        # No hidden-map callback or inferred absence. Retain the old false
        # answer only as an explicit diagnostic when the result is unknown.
        f.approximate("count:gaia-incomplete")
        return False

    def visible_spent_farms(self):
        """Join only this seat's current observation by its own resource handles."""
        return frozenset(
            u.id for u in self.bank.by_type.get("farm", ())
            if u.finished and u.resource_id and (node := self.bank.known.get(u.resource_id))
            and node[1] == "food" and node[3] == 0 and node[5] == self.view.tick
        )

    def unreserved_farm(self, site):
        # A final load still in transit was excluded when the scan began.
        b = self.bank
        if site.id in b.renewing or site.id in b.sent:
            return False
        return not any(o and o.target == site.id and o.verb in ("finish", "repair", "renew")
                       for o in b.sent.values())

    def count(self, f, code, owner, total=False, town=False):
        if self.absent_local(f, code, owner):
            return 0
        if self.has_livestock and code in (594, 958):
            return sum(not town or self.in_town(f, u) for u in self.search_objects(f, code, owner))
        b = self.bank
        if owner == self.view.owner and not town and code != 621 and not 973 <= code <= 984:
            n = sum((b.items if total else b.ready)[name] for name in self.names_for(f, code))
            if self.spent_farms and self.catalog.objects.get(code) == "farm":
                # Only direct farm counts change. Keep the buildings, searches, classes and
                # idle-farm fact intact. A reserved renewal is pending until the next View.
                f.approximate("farm:spent-counts-v1")
                n -= len(self.spent_farms)
                if total and b.renewing:
                    n += len(self.spent_farms.intersection(b.renewing))
            return n
        return sum(self.matches(f, u, code) and (total or u.finished) and (
                   not town or self.in_town(f, u)) for u in self._candidates(f, code, owner))

    def units(self, owner):
        if owner == self.view.owner:
            return self.view.own
        return tuple(u for u in self.view.visible if u.owner == owner)

    def in_town(self, f, u):
        if self.town_targets is not None and hasattr(u, "owner") and u.owner not in self.view.allies:
            return self.handle(u) in self.town_targets
        return dist(u.pos, self.seat.home) <= f.sn.get(74, self.bank.opts["danger"])

    def resource_value(self, f, code):
        b = self.bank
        if 0 <= code <= 3:
            return b.budget[STOCK[code]]
        if code == 4:
            return self.view.limit - b.used
        if code == 6:
            return self.view.age - 1
        if code == 7:
            objectives = getattr(self.view, "objectives", None)
            if objectives is None:
                # No objective system means no relics in this simulation.
                return 0
            if objectives.own_carried:
                f.approximate("resource:relic-in-transit")
            return sum(len(ids) for _, ids in objectives.own_stored)
        if code == 11:
            return self.view.pop
        if code == 19:
            return len(self.view.own)
        if code == 21:
            return len(self.view.techs)
        if code == 22:
            f.approximate("exploration:scan-time")
            return len(self.seen)*100/(self.grid.width*self.grid.height)
        if code in (37, 40):
            return self.fact_value(f, self.view.owner, 32 if code == 37 else 31, 0)
        if code == 48:
            return int(not b.ready["town_center"])
        if code == 80:
            return sum(map(lambda u: len(u.queue), self.view.own))
        if code == 81:
            return sum(bool(u.queue) for u in self.view.own)
        f.approximate(f"resource:unavailable:{code}")
        return 0

    def idle_farm_count(self, f):
        """Only a current, seat-local zero can change the experimental idle answer."""
        assigned = {u.order.target for u in self.view.own if u.order.verb == "gather"}
        count = 0
        excluded = False
        for field in self.view.own:
            if field.kind != "farm" or not field.finished or field.resource_id in assigned:
                continue
            if field.id in self.idle_spent_farms:
                excluded = True
                continue
            count += 1
        if excluded:
            f.approximate("farm:idle-spent-v1")
        return count

    def remember_unit_handles(self):
        # This is count evidence, not a targeting list. No coordinates, unit
        # kinds or referee IDs. The legacy 300 s epoch is still an estimate.
        v = self.view
        epoch = v.tick // (300 * v.hz)
        if self.mem.get("unit_count_epoch") != epoch:
            self.mem.update(unit_count_epoch=epoch, unit_count_handles={})
        seen = self.mem["unit_count_handles"]
        for u in v.visible:
            if (u.owner not in v.allies and u.finished
                    and not self.bank.public_types[u.kind].footprint):
                seen.setdefault(u.owner, set()).add(u.id)

    def direct_population(self, f, code):
        # Only the two measured direct-seat forms. No new semantics for
        # target, focus, groups, fact sums, classes or military/civilian splits.
        owner = self.seat.players.get(code)
        if self.enemy_population is not None and owner in self.enemy_population:
            f.approximate("population:enemy-total")
            return self.enemy_population[owner]
        return None

    def explored_count(self, f, owner, key, param):
        """Approximate the enemy explored list using only the current seat's contacts.

        Limit this to unit/building totals and concrete types or lines.
        Class queries, worker roles, special IDs, herd ownership and cc- facts
        retain their own semantics. Never expose a remembered handle as live.
        """
        typed = key in (25, 28)
        if typed and (param in (594, 621, 958) or 973 <= param <= 984
                      or param not in self.catalog.objects and param not in self.catalog.lines):
            return None
        building = key in (27, 28)
        names = self._type_names(param) if typed else ()
        if typed and (not names or any(name not in self.bank.public_types
                                       or bool(self.bank.public_types[name].footprint) != building
                                       for name in names)):
            return None
        f.approximate("count:explored-contacts")
        if owner not in self._explored_counts:
            # AIREF describes periodic clearing at roughly five minutes.
            # The epoch and retention of destroyed objects are uncalibrated.
            v = self.view
            start = v.tick - v.tick % (300 * v.hz)
            seen = {u.id: u for u in v.memory if start <= u.tick < v.tick}
            seen.update((u.id, u) for u in v.visible)
            counts = (Counter(), Counter())
            for u in seen.values():
                if u.owner == owner:
                    structure = bool(self.bank.public_types[u.kind].footprint)
                    if structure or u.finished:
                        counts[structure][u.kind] += 1
            self._explored_counts[owner] = counts
        row = self._explored_counts[owner][building]
        return sum(row[name] for name in names) if typed else sum(row.values())

    def fact_value(self, f, owner, key, param):
        v, b = self.view, self.bank
        local = owner == v.owner
        if (self._explored_counts is not None and not local and key in (24, 25, 27, 28)
                and (f.op.startswith("players-") or f.op in _GET) and self.stance(owner) == 3):
            count = self.explored_count(f, owner, key, param)
            if count is not None:
                return count
        if key in (52, 53):
            return self.tribute_value(f, owner, param, key == 53)
        if key == 22:
            return self.seat.ids.get(owner, -1)
        if key == 23:
            return int(owner in self.scan.active)
        if key in (25, 26, 28, 29, 44, 45, 46):
            return self.count(f, param, owner, key in (26, 29), key >= 44)
        if key in (24, 27):
            return sum(u.finished and bool(b.public_types[u.kind].footprint) == (key == 27)
                       for u in self.units(owner))
        if key == 35:
            p = self.nearest(f, owner)
            return rounded(dist(self.seat.home, p)) if p else -1
        if key == 0:
            return f.seconds
        if key == 1:
            return b.cap
        if key == 42:
            return sum(p != v.owner and self.stance(p) == param for p in self.scan.active)
        if key in (13, 14, 15, 16, 17, 18, 30, 31, 32):
            if key == 30 and local:
                return v.pop
            if key in (14, 15, 17, 18):
                if not local or not self.script_groups:
                    f.approximate("military:orders-as-roles")
                elif self.mobilize or (key in (17, 18) and self.mem.get("mobilized")):
                    f.approximate("groups:role-clock")
            count = 0
            for u in self.units(owner):
                t = b.public_types[u.kind]
                if not u.finished or not t.pop:
                    continue
                if key >= 30:
                    if key == 30 or (key == 32) == bool(t.gathers):
                        count += t.pop
                elif not t.gathers and (key >= 16) == (t.medium == "water"):
                    if self.script_groups:
                        # No transport, trade cart or other unarmed civilian
                        # is a soldier. Monks are part of the land force.
                        if not t.attack and self.catalog.classes.get(self.catalog.ids.get(u.kind)) != 918:
                            continue
                    if self.script_groups and local:
                        # The latest committed assignment, not any DUC attack.
                        role, expected = self.mem.get("group_tasks", {}).get(u.id, (None, None))
                        attack = u.id in self.mem.get("mobilized", ())
                        if t.medium != "water" and role == "group" and u.order == expected:
                            attack = True
                    else:
                        attack = getattr(getattr(u, "order", None), "verb", "") in ("attack", "raid")
                    count += key in (13, 16) or attack == (key in (14, 17))
            return count
        if key in (19, 21, 50) and owner in self.public_roster:
            civ, age, entered = self.public_roster[owner]
            if key == 19:
                return age-1
            if key == 50:
                return (v.tick-entered)//v.hz
            if not local:
                return self.civilization_id(f, civ)
        if not local:
            f.approximate(f"private:unknown:{key}")
            return -1
        if key == 2:
            return b.cap - b.used
        if key == 3:
            return v.limit - b.used
        if key == 4:
            return self.idle_farm_count(f)
        if 5 <= key <= 8:
            return self.free()[STOCK[key-5]]
        if key == 9 and 0 <= param < 4:
            return self.escrow[STOCK[param]]
        if key in (10, 11) and 0 <= param < 3:
            quote = next((q for q in getattr(v, "quotes", ()) if q.item == RES[param]), None)
            if quote is not None:
                return quote.buy if key == 10 else quote.sell
            f.approximate("market:initial-quotes")
            return ((130, 130, 169) if key == 10 else (70, 70, 91))[param]
        if key == 12:
            resource = RES[param] if 0 <= param < 4 else "food"
            if not 0 <= param < 8:
                raise ScriptError(f"unknown dropsite resource {param}")
            if param == 7 or param >= 4 and any(n.kind == "food" and n.source in ("", "hunt")
                                               for n in self.supply.values()):
                f.approximate("resource:food-source")
            ds = [u.pos for u in v.own if u.finished and resource in b.types[u.kind].accepts]
            return min((rounded(dist(pos, node.pos)) for node in self.supply.values()
                        if node.hp and node.resource(param) and not (param == 0 and (
                            node.source in ("boar", "farm", "fish_trap") or node.kind == "fish"))
                        for pos in ds), default=255 if param >= 4 else -1)
        if key == 19:
            return v.age-1
        if key == 21:
            return self.civilization_id(f, self.scan.civ)
        if key == 33:
            return f.state.roll
        if key in (34, 38):
            return int(self.resource_value(f, param)*(100 if key == 38 else 1))
        if key == 36:
            return f.get(param)
        if key == 37:
            return f.sn.get(param, 0)
        if key in (39, 40, 41):
            return sum(self.in_town(f, u) and (
                u.kind == "villager" if key == 41 else bool(b.public_types[u.kind].footprint) == (key == 39))
                       for u in b.enemies)
        if key in (47, 48, 49):
            if key == 49:
                f.approximate("count:gaia-known-only")
            return sum(n.resource(param) and (n.hp > 0 or key == 48 and param in range(4))
                       for n in self.supply.values() if not n.owner and n.source not in ("farm", "fish_trap"))
        if key == 50:
            return f.seconds - self.mem["age_since"]
        if key == 51:
            return f.status(param)
        if key in (54, 55, 56):
            f.approximate("events:no-tribute-or-special-mode")
            return 0
        raise ScriptError(f"unimplemented fact {key} ({param})")

    def civilization_id(self, f, civ):
        label = civ_name(civ)
        if label not in self.catalog.civilizations:
            f.approximate("civilization:unknown")
        return self.catalog.civilizations.get(label, -1)

    def get_fact(self, f, op, a):
        raw, param, out = a[-3:]
        key = KEYS.get(f.resolve(raw))
        if key is None:
            key = f.num(raw)
        code = None
        if op == "up-get-fact":
            ids = (self.view.owner,)
        elif "focus" in op or "target" in op:
            ids = self.players(f, -206 if "focus" in op else -207)
        else:
            code = f.num(a[0])
            ids = self.players(f, code)
        unavailable = False
        if key in (25, 26, 28, 29, 44, 45, 46):
            word = f.resolve(param)
            unavailable = word.endswith("-line") and word not in self.constants
            if unavailable:
                f.approximate(f"unavailable:line:{word}")
        if not ids:
            result = -1
        elif unavailable:
            result = 0
        elif len(ids) == 1:
            argument = f.num(param)
            value = (self.direct_population(f, code)
                     if op == "up-get-player-fact" and key == 30 and argument == 0 else None)
            result = self.fact_value(f, ids[0], key, argument) if value is None else value
        else:
            values = [self.fact_value(f, p, key, f.num(param)) for p in ids]
            reduce = {"up-get-fact-max": max, "up-get-fact-min": min, "up-get-fact-sum": sum}.get(op)
            result = reduce(values) if reduce else values[0]
        f.put(f.key(out), result)
        return bool(ids)

    def execute(self, f, op, a):
        if op in _GET:
            return self.get_fact(f, op, a)
        if op == "up-update-targets":
            self.town_targets = None
            self.town_targets = {self.handle(u) for u in self.bank.enemies if self.in_town(f, u)}
            f.event("town", count=len(self.town_targets))
            return True
        if op in ("up-find-player", "up-find-next-player"):
            self.find_player(f, op, a)
            return True
        if "type-count" in op:
            raw = a[-3]
            word = f.resolve(raw)
            if word.endswith("-line") and word not in self.constants:
                f.approximate(f"unavailable:line:{word}")
                return f.test(0, *a[-2:])
        if op == "starting-age":
            return f.test(self.mem["starting_age"], *a)
        if op == "civ-selected":
            return self.fact_value(f, self.view.owner, 21, 0) == f.num(a[0])
        if op in ("player-valid", "player-in-game", "player-resigned", "player-human",
                  "player-computer", "players-civ", "players-stance", "stance-toward"):
            code = f.num(a[0])
            # Some scripts test focus *before* advancing its zero-based cursor.
            # Keep zero out of the roster, diplomacy, search and direct queries.
            if code == -206 and f.sn.get(251) == 0 and 0 not in self.seat.players:
                return self.focus_zero_status(f, op)

            def matches(p):
                if op == "player-valid":
                    return True
                if op in ("player-in-game", "player-resigned"):
                    return (p in self.scan.active) == (op == "player-in-game")
                if op in ("player-human", "player-computer"):
                    return (p in self.seat.humans) == (op == "player-human")
                if op == "players-civ":
                    return self.fact_value(f, p, 21, 0) == f.num(a[1])
                return self.stance(p) == f.num(a[1])
            return self.owners(f, code, matches)
        if op == "up-remaining-boar-amount":
            # No strategic-number boar lure in this host. The native unknown
            # sentinel must not be replaced with the total visible food supply.
            f.approximate("resource:no-native-boar-lure")
            return f.test(65535, *a)
        if op == "resource-found":
            i = f.num(a[0])
            return 0 <= i < 4 and any(n[1] == RES[i] and n[3] for n in self.view.resources)
        if op in ("unit-count-total", "building-count-total"):
            n = sum(v for k, v in self.bank.items.items() if k in self.bank.types
                    and bool(self.bank.types[k].footprint) == (op == "building-count-total"))
        elif op in ("up-object-type-count", "up-object-type-count-total", "up-pending-objects"):
            code = f.value(*a[:2])
            n = self.count(f, code, self.view.owner, op != "up-object-type-count")
            if op == "up-pending-objects":
                n -= self.count(f, code, self.view.owner)
        elif op == "up-idle-unit-count":
            option = f.num(a[0])
            n = sum(u.order.verb == "idle" and (option != 0 or bool(self.bank.types[u.kind].gathers))
                    for u in self.view.own)
        elif op.startswith(("players-", "cc-players-")):
            key = KEYS[op.split("players-")[1]]
            param = f.num(a[1]) if len(a) == 4 else 0
            if (op == "cc-players-unit-type-count" and self.bank.book.get("script_gaia_counts", False)
                    and (param in _GAIA_LAND or param in _GAIA_FISH) and f.num(a[0]) == 0):
                return self.gaia_comparison(f, param, *a[-2:])
            if op.startswith("cc-"):
                f.approximate("count:visible-only")
            code = f.num(a[0])
            if op == "players-population" and self.enemy_population is not None:
                value = self.direct_population(f, code)
                if value is not None:
                    return f.test(value, *a[-2:])
            if op == "players-unit-count" and self.bank.book.get("script_seen_unit_count"):
                owner = self.seat.players.get(code)
                if owner in self.scan.active and owner != self.view.owner and owner not in self.view.allies:
                    f.approximate("count:seen-unit-handles")
                    return f.test(len(self.mem["unit_count_handles"].get(owner, ())), *a[-2:])
            return self.owners(f, code,
                               lambda p: f.test(self.fact_value(f, p, key, param), *a[-2:]))
        else:
            key = KEYS[op.removeprefix("up-")]
            param = f.value(*a[:2]) if len(a) == 4 else f.num(a[0]) if len(a) == 3 else 0
            n = self.fact_value(f, self.view.owner, key, param)
        return f.test(n, *a[-2:]) if a else bool(n)
