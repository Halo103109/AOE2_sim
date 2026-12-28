"""Deterministic reference world for all modes.

One tick freezes each view, accepts independent player input, plans movement
and fire, commits movement, then resolves the entire volley together.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import asdict, fields
from math import ceil, floor
from random import Random

from . import combat, contention, economy, posture
from .map import Grid, accelerator
from .model import IncomingView, LivestockIncomingView, ProjectileOwn, StanceOwn, StanceProjectileOwn
from .model import LivestockThreatView, ThreatView, LivestockReactionView, ReactionView
from .model import Contact, LivestockView, Node, Order, Own, Player, SystemsView, Tribute, Unit, View
from .model import ROSTER_VIEWS, Row, with_commands
from .rules import Rules, RESOURCES, digest, integer, number
from .systems import Systems
from .passage import Passage

try:
    from .native.command import current as command_engine
except ModuleNotFoundError as exc:
    if exc.name not in (__package__ + ".native", __package__ + ".native.command"):
        raise

    def command_engine():
        return None


class World:
    def __init__(self, grid: Grid, slots, *, seed=0, rules=None, hz=4,
                 victory="sandbox", limit_s=300, trace=True, systems=None, order_origins=None,
                 public_roster=False):
        if type(public_roster) is not bool:
            raise ValueError("public_roster must be boolean")
        self.public_roster = public_roster
        self.grid = deepcopy(grid)
        self.passage = Passage(self.grid)
        self.rules = rules or Rules.load()
        self.seed = integer(seed)
        self.hz = integer(hz, 1)
        self.tick = 0
        # None or {} keeps the original engine. Otherwise the endgame, when present,
        # owns the one effective victory mode and time limit.
        self.systems = Systems.create(systems)
        # Direct handles to the attached modules, None when disabled. The kernel itself
        # dispatches only through self.systems, so reassigning these never adds hooks.
        modules = self.systems
        self.construction = modules.construction if modules is not None else None
        self.harvest = modules.harvest if modules is not None else None
        self.livestock = modules.livestock if modules is not None else None
        self.objectives = modules.objectives if modules is not None else None
        self.battlefield = modules.battlefield if modules is not None else None
        self._auras = modules.auras if modules else None
        self._aura_specs = None
        # Sides that met an objective this tick (Slot.side); rewritten every tick by Systems.
        self.goal_sides = frozenset()
        if self.systems is not None:
            victory = self.systems.victory(victory)
            limit_s = self.systems.limit_s(limit_s)
        self.limit = self.ticks(number(limit_s, .001))
        if victory not in ("sandbox", "last_standing", "conquest"):
            raise ValueError("unknown victory condition")
        self.victory = victory
        self.outcome = None
        self.players = {}
        self.units = {}
        self.nodes = {}
        self.shots = []
        self.events = []
        self.trace = trace
        self.counts = Counter()
        self.losses = Counter()
        self.produced = Counter()
        self.constructed = Counter()
        self.renewed = Counter()
        self.ages = {}
        self.peak_pop = Counter()
        self._producers = frozenset(
            name for s in self.rules.types.values() for name in (s.producer, *s.producers) if name
        )
        self._next_node = 1
        # unit -> (accepted commands for its task, tick of the last one). Bookkeeping for the
        # owner's View only: no rule reads it, and the checksum covers the state it follows from.
        self.commanded = {}
        self.routes = {}
        self._mapped = {}
        self.streams = {}
        self._dirty = True
        for s in sorted(slots, key=lambda e: e.id):
            if s.id in self.players:
                raise ValueError("duplicate slot")
            p = Player(s, list(s.stock), dict(self.rules.types), s.age)
            self.players[s.id] = p
            self.ages[s.id] = {s.age: 0}
            self.routes[s.id] = Grid(self.grid.rows, self.grid.heights)
            self._mapped[s.id] = frozenset()
            faction = self.rules.civilizations.get(s.civ)
            triggers = dict(faction.on_research) if faction else {}
            initial = sorted((t for t in self.rules.techs.values() if 0 < t.new_age <= s.age),
                             key=lambda t: (t.new_age, t.name))
            for tech in initial:
                if (tech.upgrades or tech.changes or tech.effects or tech.rates or tech.supplies
                        or tech.name in triggers):
                    p.techs.append(tech.name)
            for name in s.techs:
                tech = self.rules.techs.get(name)
                if tech is None or tech.new_age or name in p.techs:
                    raise ValueError("set starting age on slot and specify unique known upgrades")
                p.techs.append(name)
            self._configure(p)
        # None resolves simultaneous commands by seat id. Otherwise a start index per
        # seat, ranked anew for every tick by sim.contention.
        self.order_origins = (None if order_origins is None
                              else contention.check(order_origins, self.players))
        if not self.players or (victory != "sandbox" and
                len({p.slot.side for p in self.players.values()}) < 2):
            raise ValueError("competitive modes require at least two different sides")
        if self.systems is not None:
            self.systems.bind(self)

    def _configure(self, p):
        """Rebuild independent seat definitions from immutable inputs in research order."""
        p.types, p.definitions, p.rates, p.supplies, p.aliases, p.disabled = (
            self.rules.profile(p.slot.civ, p.techs)
        )
        faction = self.rules.civilizations.get(p.slot.civ)
        if faction:
            p.extra_housing = p.slot.cap if faction.free_housing else faction.housing

    def rng(self, stream):
        """Names isolate maps, independent events, and exploratory decisions."""
        if stream not in self.streams:
            self.streams[stream] = Random(f"{self.seed}/{stream}")
        return self.streams[stream]

    def ticks(self, seconds):
        return ceil(seconds*self.hz - 1e-10)

    @property
    def time(self):
        return self.tick / self.hz

    def event(self, kind, actor, **payload):
        self.counts[kind] += 1
        if self.trace:
            self.events.append(dict(tick=self.tick, event=kind, actor=actor, **payload))

    def spawn(self, owner, kind, pos, *, hp=None, garrison=0, foundation=False, _producer=None):
        p = self.players[owner]
        kind = p.aliases.get(kind, kind)
        if kind in p.disabled:
            raise ValueError(f"disabled unit or structure {kind}")
        spec = p.types[kind]
        if not self.grid.contains(pos) or p.defeated:
            raise ValueError("invalid spawn")
        hp = hp if hp is not None else spec.hp
        if not 0 < number(hp) <= spec.hp or integer(garrison) > spec.garrison:
            raise ValueError("invalid health or crew")
        if foundation and not spec.footprint:
            raise ValueError("only structures can be foundations")
        if _producer is not None:
            shelter = self.systems and self.systems.shelter
            if (not shelter or self.units.get(_producer.id) is not _producer or pos != _producer.pos
                    or not shelter.admits(self, _producer, p, spec)):
                raise ValueError("invalid held production")
        # Per-player sequence: hidden enemy production cannot change our next id.
        uid = (owner << 32) + p.next_id
        if spec.footprint:
            tiles = set(self.grid.footprint(pos, spec.dimensions))
            if (any(not v.inside and not self.spec(v).footprint and (floor(v.x),floor(v.y)) in tiles
                    for v in self.units.values()) or
                    any(n.amount and (floor(n.pos[0]),floor(n.pos[1])) in tiles for n in self.nodes.values())):
                raise ValueError("structure footprint occupied")
            self.grid.place(pos, spec, uid)
            if kind in self.rules.supplies:
                self.grid.walkable.add(uid)
        elif _producer is None and not self.grid.allows(pos, spec.medium):
            raise ValueError(f"cannot place {kind} at {pos}")
        p.next_id += 1
        unit = Unit(uid, owner, kind, *pos, hp, Order(uid, "guard" if spec.footprint else "idle"),
                    capacity_used=garrison)
        self.units[uid] = unit
        if _producer is not None:
            unit.inside = _producer.id
            _producer.capacity_used += 1
            shelter.recruits.add(uid)
        self._aura_specs = None
        self._dirty = True
        if foundation:
            unit.builders_needed = max(self.ticks(spec.seconds), 1)
        else:
            p.housing += spec.housing
            if kind in self.rules.supplies:
                resource, amount = p.supplies[kind]
                self.resource(resource, pos, amount, medium=spec.medium, farm=uid)
        p.pop += spec.pop
        self.peak_pop[owner] = max(self.peak_pop[owner], p.pop)
        self.event("spawn", uid, owner=owner, kind_name=kind, pos=tuple(pos), hp=hp,
                   garrison=garrison, foundation=foundation)
        return uid

    def resource(self, kind, pos, amount, *, medium="land", farm=0, source=None, blocks=False):
        """Create a node. ``source`` names a harvest source (requires the harvest system);
        a field without one takes ``farm_sources[structure kind]`` when configured. Every
        check runs before anything is created, so a refused call leaves the world as it was."""
        if kind not in RESOURCES or not self.grid.contains(pos) or medium not in ("land", "water"):
            raise ValueError("bad resource")
        if not farm and not self.grid.allows(pos, medium):
            raise ValueError("resource on invalid terrain")
        self.passage.validate(self, blocks, kind, pos, medium, farm)
        amount = integer(amount, 1)
        # A hidden farm must not change IDs seen by another seat, including
        # when both players complete a field on the same tick.
        uid = -(1 << 64)-farm if farm else -self._next_node
        if uid in self.nodes or (farm and farm not in self.units):
            raise ValueError("invalid resource site")
        harvest = self.systems.harvest if self.systems is not None else None
        if source is None and farm and harvest is not None:
            source = harvest.farm_sources.get(self.units[farm].kind)
        if source is not None:
            if harvest is None:
                raise ValueError("a resource source needs the harvest system")
            harvest.check(source, kind, medium)
        animal = self.livestock and self.livestock.tracks(source)
        if animal:
            self.livestock.check(kind, medium, farm, blocks, source=source, amount=amount)
        node = self.nodes[uid] = Node(uid, kind, tuple(pos), amount, medium, farm)
        if source is not None:
            try:
                harvest.register(self, node, source)
            except Exception:
                del self.nodes[uid]
                raise
        if animal:
            self.livestock.register(uid, source, node.pos)
        if not farm:
            self._next_node += 1
        else:
            self.units[farm].resource_id = uid
        if blocks:
            self.passage.register(self, self.nodes[uid])
        self._dirty = True
        return uid

    def travel_grid(self, owner):
        """Physical passability for a step, including this seat's current gate grants."""
        return self.passage.travel_grid(self.grid, owner)

    def route_version(self, owner):
        """Last part of every cached path key. A new value discards the path."""
        if self.systems is not None and self.systems.navigation:
            return 0            # the module clears affected paths itself
        return self.routes[owner].revision

    def spec(self, unit):
        """Effective per-unit attributes. A single snapshot governs planning and firing."""
        if self._auras:
            if self._aura_specs is None:
                self._aura_specs = self._auras.snapshot(self)
            if unit.id in self._aura_specs:
                return self._aura_specs[unit.id]
        return self.players[unit.owner].types[unit.kind]

    def allied(self, a, b):
        """Combat protection: same Slot side, or a relations alliance or truce."""
        if self.systems is not None and self.systems.relations is not None:
            return self.systems.allied(self, a, b)
        return self.players[a].slot.side == self.players[b].slot.side

    def partner(self, a, b):
        """Full partner for tribute, trade and shared sight. A truce does not qualify."""
        if self.systems is not None and self.systems.relations is not None:
            return self.systems.partner(self, a, b)
        # Without relations the two coincide; delegate so an overridden allied() stays consistent.
        return self.allied(a, b)

    def _visibility(self):
        if (api := accelerator()) is not None:
            from .native.engine import visibility
            sources = ({k: self.systems.vision(self, k) for k in self.players}
                       if self.systems and self.systems.relations
                       and self.systems.relations.shared_vision else None)
            return visibility(api, self, sources)
        buckets = {}
        for u in self.units.values():
            if u.inside:
                continue
            sight = self.spec(u).sight if not u.builders_needed else 2.
            watch = u.x, u.y, sight*sight
            for i in range(int((u.x-sight)//8), int((u.x+sight)//8)+1):
                for j in range(int((u.y-sight)//8), int((u.y+sight)//8)+1):
                    buckets.setdefault((u.owner, i, j), []).append(watch)

        # Shared sight comes only from direct partners, never from a partner's partner.
        sharers = ({k: self.systems.vision(self, k) for k in self.players}
                   if self.systems is not None else {})

        def seen(owner, point):
            x, y = point
            for viewer in sharers.get(owner, (owner,)):
                for ox, oy, radius2 in buckets.get((viewer, int(x//8), int(y//8)), ()):
                    dx, dy = x-ox, y-oy
                    if dx*dx + dy*dy <= radius2:
                        return True
            return False
        return seen

    def _refresh(self):
        if not self._dirty:
            return
        seen = self._visibility()
        undo = self._sight_undo()
        try:
            self._update_sight(seen)
        except BaseException:
            # No seat may keep a view that mixes two ticks.
            undo()
            raise
        self._dirty = False
        if self.tick == 0 and self.systems is not None and self.systems.objectives is not None:
            self.systems.objectives.sync(self)

    def _sight_undo(self):
        """Capture everything _update_sight writes. Containers keep their identity."""
        saved = [(live, live.copy()) for p in self.players.values()
                 for live in (p.visible, p.memory, p.handles, p.identities, p.resources)]
        saved += [(live, live.copy()) for live in
                  (self._mapped, self.passage.grants, self.passage.physical)]
        # Layers replace these values instead of changing them in place.
        layers = [(g, g.solid, g.forest, g.walkable, g.revision) for g in self.routes.values()]

        def undo():
            for live, old in saved:
                live.clear()
                live.update(old)
            for g, solid, forest, walkable, revision in layers:
                g.solid, g.forest, g.walkable, g.revision = solid, forest, walkable, revision
        return undo

    def _update_sight(self, seen):
        for owner, p in self.players.items():
            p.visible.clear()
            mapped = {(u.id, u.kind, u.pos) for u in self.units.values()
                      if u.owner == owner and self.spec(u).footprint}
            for u in self.units.values():
                if u.owner == owner or u.inside or not seen(owner, u.pos):
                    continue
                p.visible.add(u.id)
                if u.id not in p.handles:
                    handle = len(p.handles) + 1
                    p.handles[u.id] = handle
                    p.identities[handle] = u.id
                p.memory[u.id] = Contact(p.handles[u.id], u.owner, u.kind, u.pos, u.hp, self.tick,
                                         not u.builders_needed)
            for uid, remembered in tuple(p.memory.items()):
                if uid not in p.visible and seen(owner, remembered.pos):
                    del p.memory[uid]
                elif self.rules.types[remembered.kind].footprint:
                    mapped.add((uid, remembered.kind, remembered.pos))
            if mapped != self._mapped[owner]:
                # Only known obstacles participate in planning.
                layer = self.routes[owner]
                layer.solid = {cell: uid for uid, kind, pos in sorted(mapped)
                               if kind not in self.rules.supplies
                               for cell in layer.footprint(pos, self.rules.types[kind].dimensions)}
                layer.revision += 1
                self._mapped[owner] = frozenset(mapped)
            for n in self.nodes.values():
                if n.farm and n.farm >> 32 != owner:
                    continue
                animal = self.livestock and self.livestock.animals.get(n.id)
                if (animal and animal.keeper == owner) or seen(owner, n.pos):
                    p.resources[n.id] = (n.id, n.kind, n.pos, n.amount, n.medium, self.tick)
                elif animal and n.id in p.resources:
                    # A mobile target can leave the old location. Do not let a remembered
                    # gather order track it under fog, or recycle its seat-local handle.
                    old = p.resources[n.id]
                    if old[3] and seen(owner, old[2]):
                        p.resources[n.id] = (*old[:3], 0, *old[4:])
            self.passage.update(self, owner, mapped, seen)

    def contact_id(self, owner, actor):
        """Referee helper. Policies must take target handles from visible contacts."""
        self._refresh()
        known = self.players[owner].memory.get(actor)
        return known.id if known else None

    def resource_handle(self, owner, node):
        """Translate a referee node to this seat's negative, first-sight handle."""
        self._refresh()
        return next((-i for i, key in enumerate(self.players[owner].resources, 1)
                     if key == node), None)

    def _carried_pos(self, unit):
        if not unit.inside:
            return unit.pos
        cur = unit
        seen = {cur.id}
        while cur.inside:
            host = self.units.get(cur.inside)
            if host is None or host.id in seen:
                break
            seen.add(host.id)
            cur = host
        return cur.pos

    def observe(self, owner):
        view = self._observe(owner)
        if self.public_roster:
            # Scoreboard facts only. Pending research and other seats' stock stay private.
            rows = tuple((k, p.slot.civ, p.age, self.ages[k][p.age]) for k, p in self.players.items())
            view = ROSTER_VIEWS[type(view)](*(getattr(view, f.name) for f in fields(view)), rows)
        return with_commands(view, tuple((u.id, *self.commanded[u.id]) for u in view.own if u.id in self.commanded))

    def _observe(self, owner):
        self._refresh()
        p = self.players[owner]
        # The insertion order of known nodes is append-only. A hidden prefix
        # in the map, or a farm in another base, cannot shift these handles.
        sites = {node: -i for i, node in enumerate(p.resources, 1)}

        def public_order(u):
            if u.order.verb == "attack":
                return Order(u.id, "attack", p.handles[u.order.target])
            if u.order.verb == "gather":
                return Order(u.id, "gather", sites[u.order.target])
            return u.order

        weapons = self.systems.projectiles if self.systems else None

        reactions = self.systems.posture if self.systems else None

        def own_unit(u):
            info = (u.id, u.kind, self._carried_pos(u), u.hp, public_order(u), u.ready, u.inside,
                    u.capacity_used, not u.builders_needed, tuple(j.item for j in u.queue),
                    u.cargo, u.cargo_kind, sites.get(u.resource_id, 0))
            if weapons and self.spec(u).projectile:
                weapon = weapons.weapon(u.kind)
                if weapon:
                    if reactions:
                        return StanceProjectileOwn(*info, weapon.leads(p.techs), reactions.stance(u))
                    return ProjectileOwn(*info, projectile_lead=weapon.leads(p.techs))
            if reactions:
                return StanceOwn(*info, reactions.stance(u))
            return Own(*info)

        own = tuple(own_unit(u) for u in self.units.values() if u.owner == owner)
        building = tuple(sorted(p.handles[i] for i, site in p.work_seen.items()
                                if i in p.visible and site in p.visible))
        view = View(self.tick, self.hz, owner, tuple(k for k in self.players if self.allied(owner, k)),
                    tuple(p.stock), p.age, p.pop, p.limit, tuple(p.techs), own,
                    tuple(p.memory[k] for k in sorted(p.visible, key=p.handles.__getitem__)),
                    tuple(c for k, c in p.memory.items() if k not in p.visible),
                    tuple((sites[node], *row[1:]) for node, row in p.resources.items()), building,
                    tuple(k for k, other in self.players.items() if not other.defeated),
                    p.slot.cap, p.slot.civ, tuple(sorted(p.disabled)))
        if self.systems is None:
            return view
        base = {f.name: getattr(view, f.name) for f in fields(View)}
        extra = self.systems.view(self, owner)
        if self.systems.incoming:
            launches = self.systems.incoming.public(owner)
            extra["activity"] = self.systems.incoming.activity(self, owner)
            alerts = self.systems.incoming.threat_mode
            if alerts:
                extra["threats"] = self.systems.incoming.recent(self, owner)
            if self.systems.incoming.reactions:
                extra["warnings"] = self.systems.incoming.warnings(owner)
            if self.livestock:
                cls = (LivestockReactionView if "warnings" in extra else
                       LivestockThreatView if alerts else LivestockIncomingView)
                return self.livestock.view(cls)(**base, **extra, incoming=launches,
                                                **self.livestock.fields(self, owner))
            cls = (ReactionView if "warnings" in extra else
                   ThreatView if alerts else IncomingView)
            return cls(**base, **extra, incoming=launches)
        if self.livestock:
            return self.livestock.view(LivestockView)(**base, **extra, **self.livestock.fields(self, owner))
        return SystemsView(**base, **extra)

    def _install(self, owner, order):
        p = self.players[owner]
        if self.livestock and type(order.actor) is int and order.actor < 0:
            return self.livestock.command(self, p, order)
        u = self.units.get(order.actor)
        if not u or u.owner != owner or u.inside or p.defeated:
            return "unavailable"
        if self.systems is None:
            return self._command(owner, p, u, order)
        before = u.order
        if order.verb in self.systems.verbs:
            reason = self.systems.command(self, u, order)
        else:
            reason = self._command(owner, p, u, order)
        if not reason:
            self.systems.replaced(self, u, before)
        return reason

    def _command(self, owner, p, u, order):
        kind = order.verb
        spec = self.spec(u)
        if kind in ("train", "research", "cancel", "gather", "drop", "build", "renew", "finish", "board", "unload"):
            return economy.command(self, u, order)
        if kind == "retire":
            if order.target or order.item or order.point is not None:
                return "invalid_retire"
            if u.builders_needed:
                return "use_cancel_build"
            return ""
        if kind not in ("attack", "move", "assault", "guard", "idle"):
            return "unknown"
        if kind in ("move", "assault"):
            if not spec.speed or not self.grid.contains(order.point):
                return "invalid_destination"
        if kind == "attack":
            if not spec.attack or order.target not in p.visible or order.target not in self.units or self.allied(
                    owner, self.units[order.target].owner):
                return "no_visible_enemy"
            if not combat.can_target(spec, self.spec(self.units[order.target])):
                return "incompatible_target"
        if u.order != order:
            u.assign(order)
            if kind == "attack":
                u.last_target = self.units[order.target].pos
        return ""

    def _setting(self, order):
        """Unit and building settings are independent of the primary order."""
        return self.systems and (
            self.systems.posture and order.verb == "stance"
            or self.systems.shelter and order.verb == "hold_inside"
            or self.construction and self.construction.independent_rally and order.verb == "rally")

    def commissioned(self, order):
        """Count one accepted command for a unit's task and return its ``Row.serial``.

        Every executor of ``issue`` calls this once per accepted order, as it carries them out.
        """
        if order.actor not in self.units or isinstance(order, Tribute) or self._setting(order):
            return None
        count, _ = self.commanded.get(order.actor, (0, 0))
        self.commanded[order.actor] = serial = count + 1, self.tick
        return serial

    def _separate_exits(self, pending):
        """Buildings receiving only individually addressed exits in this batch.

        A whole-building exit or any other primary order keeps the usual conflict
        rule. Transport movement, ownership and available exit space are unchanged.
        """
        if not self.construction or not self.construction.passenger_exits:
            return ()
        first, separate, shared = set(), set(), set()
        for owner, o in pending:
            if isinstance(o, Tribute) or self._setting(o):
                continue
            key = owner, o.actor
            if o.verb != "unload" or type(o.target) is not int or o.target <= 0:
                shared.add(key)
            elif key in first:
                u = self.units.get(o.actor)
                if u and u.owner == owner and self.spec(u).footprint and not self.spec(u).transport:
                    separate.add(key)
            else:
                first.add(key)
        return separate - shared

    def issue(self, intents):
        """Freeze sight before resolving conflicting orders; tuple order breaks own budget ties.

        Seats settle by id, or by this tick's arrangement when order origins are
        set. Receipts always return by seat id, then in each seat's tuple order. Each is
        a ``model.Row``, which also tells where an accepted command stands among its unit's.
        """
        engine = command_engine()
        return self._issue(intents) if engine is None else engine.issue(self, intents)

    def _issue(self, intents):
        """The Python reference behind ``issue``. Optional executors must match it exactly."""
        if self.outcome is not None:
            raise ValueError("closed world")
        self._refresh()
        pending = []
        for owner, orders in intents.items():
            if owner not in self.players:
                raise ValueError(f"unknown player {owner}")
            sites = None
            for o in orders:
                if not isinstance(o, Order):
                    raise TypeError("expected Order")
                if o.point is not None:
                    o = Order(o.actor, o.verb, o.target, tuple(o.point), o.item)
                if o.verb == "attack" and o.target in self.players[owner].identities:
                    o = Order(o.actor, o.verb, self.players[owner].identities[o.target], o.point, o.item)
                if o.verb == "gather":
                    if sites is None:
                        sites = tuple(self.players[owner].resources)
                    target = (sites[-o.target - 1] if type(o.target) is int
                              and -len(sites) <= o.target < 0 else 0)
                    o = Order(o.actor, o.verb, target, o.point, o.item)
                pending.append((owner, o))
        # A typed transfer uses an already built market as proof of access.
        # It debits immediately and installs no persistent unit task. Multiple
        # resources can be sent through that same market in one PER scan.
        # Two writes to the same setting still conflict at this boundary.
        separate = self._separate_exits(pending)

        def channel(owner, order):
            if separate and order.verb == "unload" and (owner, order.actor) in separate:
                return owner, order.actor, "unload", order.target
            return owner, order.actor, order.verb if self._setting(order) else ""

        counts = Counter(channel(owner, o) for owner, o in pending if not isinstance(o, Tribute))
        result, retired = [], []
        rank = (None if self.order_origins is None
                else contention.ranks(self.order_origins, self.seed, self.tick))
        for owner, o in sorted(pending, key=lambda pair: pair[0] if rank is None else rank[pair[0]]):
            conflict = not isinstance(o, Tribute) and counts[channel(owner, o)] > 1
            reason = "conflict" if conflict else self._install(owner, o)
            result.append(Row.of(owner, o.actor, reason, None if reason else self.commissioned(o)))
            if o.verb == "retire" and not reason:
                retired.append(o.actor)
            self.event("rejected" if reason else "accepted", o.actor, owner=owner, verb=o.verb,
                       target=o.target, point=o.point, item=o.item, reason=reason)
        # Retire only after validating simultaneous commands against frozen sight.
        for actor in retired:
            if actor in self.units:
                self.kill(self.units[actor], 0, reason="retired")
        if self._auras:
            self._aura_specs = None
        if rank is not None:
            result.sort(key=lambda row: row[0])
        return tuple(result)

    def kill(self, unit, source, reason="combat"):
        spec = self.spec(unit)
        owner = self.players[unit.owner]
        self.losses[unit.owner, unit.kind] += 1
        owner.pop -= spec.pop
        if not unit.builders_needed:
            owner.housing -= spec.housing
        if spec.footprint:
            self.grid.remove(unit.pos, spec)
        if unit.inside:
            unit.x, unit.y = self._carried_pos(unit)
        self.event("death", unit.id, owner=unit.owner, kind_name=unit.kind,
                   source=source, pos=unit.pos, reason=reason)
        del self.units[unit.id]
        self.commanded.pop(unit.id, None)
        economy.on_death(self, unit, source)
        self._dirty = True
        # Class-level dispatch: a subclass may override the hook; deaths never reach a
        # per-instance attribute that only endgame clearing looks up.
        type(self).on_removed(self, unit)
        self._aura_specs = None

    def on_removed(self, unit):
        """One hook for every unit leaving the world: deaths (World.kill) and endgame
        clearing (sim.endgame, after economy.on_death). Dispatches to the systems."""
        if self.systems is not None:
            self.systems.on_removed(self, unit)

    def _finish(self):
        systems = self.systems
        if systems is not None:
            # Harvest decay and objective timers feed this tick's outcome (w.goal_sides).
            systems.settle(self)
        if systems is not None and systems.endgame is not None:
            systems.endgame.finish(self)
        else:
            self._settle()
        if systems is not None:
            systems.finish(self)

    def _settle(self):
        if self.victory != "sandbox":
            living = set()
            for u in self.units.values():
                spec = self.spec(u)
                if (self.victory == "last_standing" or not spec.footprint or
                        (not u.builders_needed and u.kind in self._producers)):
                    living.add(u.owner)
            for k, p in self.players.items():
                if k not in living and not p.defeated:
                    p.defeated = True
                    self.event("defeated", 0, owner=k)
            sides = {self.players[k].slot.side for k in living}
            if len(sides) <= 1 and not self.shots:
                self.outcome = {"status": "win" if sides else "draw", "winners":
                                [k for k, p in self.players.items() if p.slot.side in sides]}
        if self.outcome is None and self.tick >= self.limit:
            self.outcome = dict(status="timeout", winners=[])
        if self.outcome is not None:
            self.event("ended", 0, **self.outcome)

    def step(self, intents=None):
        if self.outcome is not None:
            raise ValueError("cannot step a finished match")
        self._refresh()
        if intents:
            self.issue(intents)
        self.tick += 1
        if self._auras:
            for uid, amount in self._auras.heal(self).items():
                self.event("regen", uid, amount=amount, hp=self.units[uid].hp)
            self._aura_specs = self._auras.snapshot(self)
        missiles = self.systems.projectiles if self.systems else None
        if missiles:
            missiles.begin(self)
        bursts = self.systems.bursts if self.systems else None
        if bursts:
            bursts.observe(self)
        for p in self.players.values():
            p.work_seen.clear()
        if self.systems is not None and self.systems.navigation:
            self.systems.navigation.update(self)
        moves = {}
        committed = []
        for u in list(self.units.values()):
            if u.inside or u.builders_needed or self.players[u.owner].defeated:
                continue
            if u.order.verb in ("gather", "drop", "finish", "board"):
                economy.plan(self, u, moves)
            elif self.systems is not None and u.order.verb in self.systems.planned:
                self.systems.plan(self, u, moves)
            elif (u.order.verb != "idle"
                  or self.systems and self.systems.posture and posture.eligible(self.spec(u))):
                combat.plan(self, u, moves, committed)
        combat.move(self, moves)
        combat.release(self, committed)
        combat.resolve(self)
        if missiles:
            missiles.clear()
        economy.produce(self)
        self._dirty = True
        self._finish()
        self.passage.harvested(self)
        self._aura_specs = None

    def advance(self, intents=None, *, until):
        """Advance to an absolute time (seconds). The last tick can end sooner on victory."""
        tick = self.ticks(number(until))
        if tick < self.tick or abs(tick / self.hz - until) > 1e-8:
            raise ValueError("until must be a future tick boundary")
        receipts = self.issue(intents) if intents else ()
        while self.tick < tick and self.outcome is None:
            self.step()
        return receipts

    def result(self):
        return dict(time=self.time, tick=self.tick, seed=self.seed, rules=self.rules.label,
                    fingerprint=self.rules.fingerprint, events=dict(self.counts),
                    **deepcopy(self.outcome or dict(status="running", winners=[])))

    def snapshot(self):
        return deepcopy(self)

    def fork(self, snapshot=None):
        return deepcopy(self if snapshot is None else snapshot)

    def checksum(self):
        """State for deterministic comparisons, including queues, hidden memory and RNG."""
        self._refresh()
        return digest(dict(seed=self.seed, hz=self.hz, tick=self.tick, limit=self.limit, mode=self.victory,
                           profile=self.rules.fingerprint, rows=self.grid.rows, revision=self.grid.revision,
                           units=[asdict(u) for u in self.units.values()],
                           nodes=[asdict(n) for n in self.nodes.values()], shots=[asdict(s) for s in self.shots],
                           players=[dict(slot={k:v for k,v in asdict(p.slot).items() if k != "civ" or v},
                                         stock=p.stock, age=p.age, techs=p.techs,
                                         seq=p.next_id, pop=p.pop, housing=p.housing, reserved=p.reserved,
                                         handles=p.handles, path_revision=self.routes[p.slot.id].revision,
                                         memory=[asdict(c) for c in p.memory.values()], defeated=p.defeated,
                                         resources=p.resources, site_order=list(p.resources), totals=p.totals,
                                         **({"work_seen": p.work_seen} if p.work_seen else {}))
                                    for p in self.players.values()],
                           completed=sorted(self.constructed.items()), renewed=sorted(self.renewed.items()),
                           ages=self.ages,
                           produced=sorted(self.produced.items()), losses=sorted(self.losses.items()),
                           peak=self.peak_pop, next_node=self._next_node,
                           rng={k: v.getstate() for k, v in self.streams.items()}, outcome=self.outcome,
                           **self.passage.state(self),
                           **({} if self.order_origins is None else {"order_priority": {
                               "scheme": contention.SCHEME, "origins": sorted(self.order_origins.items())}}),
                           **({"public_roster": True} if self.public_roster else {}),
                           **({} if self.systems is None else {"systems": self.systems.state()})))
