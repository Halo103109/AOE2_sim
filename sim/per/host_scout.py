"""Explicit scout tasks and retreats on public terrain. No autonomous strategy."""
from math import dist

from .language import ScriptError
from .targeting import tile


class Scouts:
    facts = {}
    actions = {"up-send-scout": 2, "up-reset-scouts": 0, "up-retreat-now": 0, "up-retreat-to": 3}

    def prepare_scouts(self):
        # Keep ownership only while the visible order is still ours. A later
        # attack, new destination, completed path or lost unit breaks the lease.
        self.retreat_orders = set()
        self.scout_orders = set()
        self.scout_moves = self.mem.get("scout_moves", {})
        for key, expected in list(self.scout_moves.items()):
            if key not in self.own or self.own[key].order != expected:
                del self.scout_moves[key]
        self.explorers = self.mem.get("explorers", {})
        for key, (group, expected) in list(self.explorers.items()):
            if key not in self.own or self.own[key].order != expected:
                del self.explorers[key]

    def dedicated_scout(self, unit):
        code = self.catalog.ids.get(unit.kind)
        return self.catalog.classes.get(code) == 947 or self.catalog.base.get(code, code) == 448

    def remember_scout_moves(self):
        # Only a move actually issued by this seat's script in a prior scan
        # can be handed off. Never take an unrelated external movement order.
        for actor, order in self.bank.sent.items():
            if actor in self.scout_orders or order is not None:
                self.scout_moves.pop(actor, None)
            if (order and order.verb == "move" and actor not in self.scout_orders
                    and actor not in self.retreat_orders
                    and actor in self.own and self.dedicated_scout(self.own[actor])):
                self.scout_moves[actor] = order
        if self.scout_moves:
            self.mem["scout_moves"] = self.scout_moves
        else:
            self.mem.pop("scout_moves", None)

    def scout_point(self, f, method):
        home = tile(self.seat.home)
        if method == 3:
            target = self.focus(f, 249)
            known = [u for u in (*self.view.visible, *self.view.memory)
                     if u.owner == target and target != self.view.owner
                     and target not in self.view.allies and self.bank.public_types[u.kind].footprint
                     and self.catalog.classes.get(self.catalog.ids.get(u.kind)) != 927
                     and "wall" not in u.kind]
            if known:
                p = min(known, key=lambda u: (dist(home, u.pos), u.id)).pos
                return self.bound(tuple(c+f.state.random.randint(-8, 8) for c in tile(p)))
            method = 1
        if method == 6:
            # Allies' unseen spawn coordinates are not available to the scout.
            homes = [home] + [tile(u.pos) for u in (*self.view.visible, *self.view.memory)
                              if u.owner in self.view.allies and u.kind == "town_center"]
            points = (tuple(n-1-v for n, v in zip(self.extent, h)) for h in homes)
            return min(points, key=lambda p: dist(home, p))
        return self.origin(f, method)

    def scout_candidates(self, group):
        medium = "land" if group == 101 else "water"
        grouped = {h for targets in self.groups.values() for h in targets}
        for unit in self.view.own:
            spec = self.bank.types[unit.kind]
            if (not unit.finished or unit.inside or unit.id in self.bank.sent
                    or not spec.speed or spec.footprint or spec.gathers or spec.transport
                    or not spec.attack or spec.medium != medium or self.handle(unit) in grouped):
                continue
            assigned = unit.id in self.explorers
            if not assigned and unit.order.verb not in ("idle", "guard") and unit.id not in self.scout_moves:
                continue
            yield (not assigned, not self.dedicated_scout(unit), -spec.speed, unit.id), unit

    def scout_destination(self, unit, point):
        grid, facing = self.bank.gov.grid, self.seat.facing
        medium = self.bank.types[unit.kind].medium
        center = tuple(t+.5 for t in point)
        # Never route with hidden enemy obstructions. Water opposite a player's
        # home may be far from land, so project onto a coastline if necessary.
        cells = grid.around(center, 3, medium, facing=facing)
        if not cells and medium == "water":
            cells = grid.around(center, grid.width+grid.height, medium, facing=facing)
        for goal in cells[:4]:
            if tile(unit.pos) == tile(goal):
                continue
            if grid.route(unit.pos, goal, medium, 0, facing):
                return goal
        return None

    def retreat(self, f, a):
        """Return eligible soldiers. A live exploration task is not a soldier order."""
        b, grid, facing = self.bank, self.bank.gov.grid, self.seat.facing
        if a:
            f.approximate("manager:retreat-to-object")
            dest, unit = f.num(a[0]), f.value(*a[1:])
            candidates = [u for u in self.view.own if u.finished and not u.inside
                          and self.matches(f, u, dest)]
            if not candidates:
                b.failures.append(("up-retreat-to", str(dest), "no_retreat_target"))
                return
            home = f.state.random.choice(candidates)
        else:
            f.approximate("manager:retreat-land-to-home")
            home = min((u for u in self.view.own if u.kind == "town_center" and u.finished),
                       key=lambda u: (dist(u.pos, self.seat.home), u.id), default=None)
            if home is None:
                b.failures.append(("up-retreat-now", "", "no_home_town_center"))
                return
        width = b.types[home.kind].footprint
        avoid = grid.footprint(home.pos, b.types[home.kind].dimensions) if width else (tile(home.pos),)
        destinations = {}
        for u in self.view.own:
            spec = b.types[u.kind]
            if (not u.finished or u.inside or not spec.speed or spec.footprint
                    or u.id in self.explorers or dist(u.pos, home.pos) <= 6):
                continue
            if a:
                if not self.matches(f, u, unit):
                    continue
            elif spec.medium != "land" or spec.gathers or spec.transport or not spec.attack:
                continue
            if spec.medium not in destinations:
                destinations[spec.medium] = grid.around(home.pos, 6, spec.medium, avoid=avoid, facing=facing)
            goals = destinations[spec.medium]
            # Reset immediately followed by retreat releases the scout for
            # this command. Preserve all unrelated same-scan reservations.
            reset = u.id in self.scout_orders
            if u.id in b.sent and not reset:
                continue
            goal = next((p for p in sorted(goals, key=lambda p: dist(p, u.pos))
                         if grid.route(u.pos, p, spec.medium, 0, facing)), None)
            if goal is None:
                b.failures.append(("up-retreat-to" if a else "up-retreat-now", u.kind, "no_route_home"))
                continue
            if reset:
                self.scout_orders.remove(u.id)
                del b.sent[u.id]
            if b.send(u, "move", point=goal):
                self.retreat_orders.add(u.id)
                f.event("retreat", actor=self.handle(u), x=int(goal[0]), y=int(goal[1]))

    def execute(self, f, op, a):
        if op in ("up-retreat-now", "up-retreat-to"):
            return self.retreat(f, a)
        bank = self.bank
        if op == "up-reset-scouts":
            f.approximate("manager:explicit-land-scouts")
            for actor, (group, order) in list(self.explorers.items()):
                if group != 101:
                    continue
                unit = self.own[actor]
                if actor in self.scout_orders:
                    # A send followed by reset in one scan must not leak a move.
                    del bank.sent[actor]
                    self.scout_orders.remove(actor)
                    if unit.order.verb != "move" or actor in self.scout_moves:
                        del self.explorers[actor]
                        continue
                if bank.send(unit, "idle"):
                    self.scout_orders.add(actor)
                    f.event("scout-reset", actor=self.handle(unit))
                del self.explorers[actor]
            return
        group, method = map(f.num, a)
        if group not in (101, 103) or method not in range(7):
            raise ScriptError(f"invalid scout group/method {group}/{method}")
        f.approximate("manager:explicit-scout-task")
        candidates = sorted(self.scout_candidates(group))
        if not candidates:
            bank.failures.append((op, str(group), "no_eligible_scout"))
            return
        point = self.scout_point(f, method)
        for _, unit in candidates:
            goal = self.scout_destination(unit, point)
            if goal and bank.send(unit, "move", point=goal):
                self.mem["explorers"] = self.explorers
                self.explorers[unit.id] = (group, bank.sent[unit.id] or unit.order)
                self.scout_orders.add(unit.id)
                f.event("scout", actor=self.handle(unit), group=group, method=method,
                        x=int(goal[0]), y=int(goal[1]))
                return
        bank.failures.append((op, str(group), "no_reachable_scout_target"))
