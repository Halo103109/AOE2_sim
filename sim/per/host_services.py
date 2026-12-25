"""Transactional world operations. Only observe one player's View and public terrain."""
from __future__ import annotations

from math import dist, floor, hypot

from ..arrival import Arrival
from ..map import Grid
from .host_catalog import LABOR
from .host_path import KnownRoutes
from .host_scenario import civ_name
from .host_points import Points
from .host_economy import Economy
from .host_facts import Facts
from .host_events import Events
from .host_reactions import react
from .host_groups import Groups, assign
from .host_objects import Objects
from .host_search import Search
from .host_orders import Orders
from .host_scout import Scouts
from . import host_labor
from .host_diplomacy import Diplomacy
from .language import ScriptError


_MODULES = (Points, Economy, Facts, Events, Objects, Search, Orders, Scouts, Diplomacy, Groups)
# Preserve first matching module, including commands valid in both positions.
_DISPATCH = {(fact, op): (module, width)
             for module in reversed(_MODULES) for fact in (False, True)
             for op, width in (module.facts if fact else module.actions).items()}


class Services(Points, Economy, Facts, Events, Objects, Search, Orders, Scouts, Diplomacy, Groups):
    modules = _MODULES
    static_constants = True
    native_registers = True     # see sim.native.ai.adapted; every module reads f.goals and f.sn

    def __init__(self, scan, controller):
        self.scan, self.view, self.seat = scan, scan.view, scan.seat
        self.bank, self.grid = scan.frame, scan.seat.grid
        self.catalog = controller.catalog
        self.seed = controller.seed
        self.script_groups = controller.script_groups
        self.taunts = controller.taunts
        self.constants = self.catalog.constants | {"max-players": max(self.seat.players)} | controller.constants
        self.allow_approximate = controller.allow_approximate
        self.auto_gather = controller.auto_gather
        self.shares_only = controller.shares_only
        self.batch_misses = controller.batch_misses
        # Books with gather_access, and auto_gather="shares" on any book, direct workers by receipts.
        # Legacy books with auto_gather=True/False keep their old bookkeeping.
        self.receipts = controller.labor_receipts
        systems = controller.support.book.get("systems")
        self.arrival = (Arrival({} if systems["arrival"] is None else systems["arrival"])
                        if isinstance(systems, dict) and "arrival" in systems else None)
        relations_cfg = (systems.get("relations") or {}) if isinstance(systems, dict) else {}
        self._gate_kinds = frozenset(relations_cfg.get("gates", ("gate",)))
        self._arrival_grids_cache = None
        self.own = {u.id: u for u in self.view.own}
        self.town_targets = None
        # Only the observer's public scoreboard. Never inspect another seat's View.
        self.public_roster = {k: (civ, age, entered) for k, civ, age, entered
                              in getattr(self.view, "public_roster", ())}
        self.transfers = []
        self.hold_updates = {}
        self.stance_updates = {}
        self.posture = "posture" in getattr(self.view, "modules", ())
        self.independent_rally = controller.independent_rally
        self.rally_updates = {}
        self.rally_targets = {}
        self._names = {}

    @classmethod
    def supports(cls, side, row):
        return any(row[0] in (module.facts if side == "fact" else module.actions)
                   for module in cls.modules)

    @classmethod
    def operand_count(cls, side, row):
        handler = _DISPATCH.get((side == "fact", row[0]))
        return handler[1] if handler else None

    def begin(self, f):
        self.mem = f.state.memory
        self.mem.setdefault("point", tuple(self.seat.home))
        if self.mem.get("age") != self.view.age:
            self.mem.update(age=self.view.age, age_since=f.seconds)
        if self.receipts:
            host_labor.refresh(self.mem, self.view)
        if self.auto_gather:
            host_labor.refresh_moves(self.mem, self.view)
            self._prune_stalled_moves()
        self.prepare_groups(f)
        self.prepare_objects(f)
        self.prepare_search(f)
        self.prepare_scouts()
        self.prepare_points(f)
        self.prepare_economy(f)
        self.start_foundations(f)
        self.prepare_events(f)
        self.mem.setdefault("starting_age", self.view.age-1)

    def sync(self, f):
        self.bank.sn.update({name: f.sn[i] for i, name in LABOR.items() if i in f.sn})

    def _canonical_dest(self, dest):
        axis = self.seat.facing
        if axis and dest[0] == int(dest[0]) and dest[0] > 0:
            return (dest[0] + axis / (1 << 28), dest[1])
        return dest

    def _arrival_grids(self):
        """Public route layers (wide, no_trees, narrow) for arrival re-verification.

        - ``wide``: only certain obstacles (own buildings, non-gate foreign buildings, locked own gates).
        - ``no_trees``: ``wide`` with foreign gates closed (wood nodes still open).
        - ``narrow``: ``no_trees`` with known living land wood nodes treated as blocking trees.
        """
        if self._arrival_grids_cache is None:
            no_trees = KnownRoutes(self.view, self.catalog.rules, self.grid).grid
            trees = {(floor(x), floor(y)) for _, kind, (x, y), amount, on, _ in self.view.resources
                     if kind == "wood" and amount and on == "land"
                     and self.grid.rows[floor(y)][floor(x)] == "."}
            if trees:
                narrow = Grid(self.grid.rows, self.grid.heights)
                narrow.solid = dict(no_trees.solid)
                narrow.walkable = set(no_trees.walkable)
                narrow.set_forest(trees)
            else:
                narrow = no_trees
            relations = getattr(self.view, "relations", None)
            foreign_gates = set()
            if relations is not None:
                gate_names = set(self._gate_kinds)
                gate_names.update(
                    self.own[uid].kind for uid, _, _ in relations.gates if uid in self.own
                )
                for c in (*self.view.visible, *self.view.memory):
                    if c.kind in gate_names and self.catalog.rules.types[c.kind].footprint:
                        foreign_gates.add((c.owner, c.id))
            if foreign_gates:
                wide = Grid(self.grid.rows, self.grid.heights)
                wide.solid = dict(no_trees.solid)
                wide.walkable = set(no_trees.walkable) | foreign_gates
            else:
                wide = no_trees
            self._arrival_grids_cache = (wide, no_trees, narrow)
        return self._arrival_grids_cache

    def _edge_target(self, routes, building, u_pos, dest, medium, facing):
        width, height = self.bank.types[building.kind].dimensions
        if not width:
            return dest
        x, y = building.pos
        cells = [p for p in routes.around(building.pos, max(width, height) * .71 + 1,
                                          medium, facing=facing)
                 if max(abs(p[0] - x) - width / 2, abs(p[1] - y) - height / 2) == .5]
        for point in sorted(cells, key=lambda p: (dist(p, u_pos) + dist(p, dest),
                                                  dist(p, u_pos))):
            if routes.straight(u_pos, point, medium) or routes.route(u_pos, point, medium, 0, facing):
                return point
        return dest

    def _crowded_at(self, u, spec, dest):
        for other in self.view.own:
            if other.id == u.id or other.inside:
                continue
            peer = self.bank.types[other.kind]
            if (not peer.footprint and peer.medium == spec.medium
                    and dist(other.pos, dest) < peer.radius + spec.radius):
                return True
        return False

    def _endpoint_reached(self, routes, u, spec, dest):
        distance = hypot(u.pos[0] - dest[0], u.pos[1] - dest[1])
        if distance <= 1e-8:
            return True
        return bool(
            self.arrival.radius
            and 1e-8 < distance <= self.arrival.radius * spec.radius
            and routes.allows(dest, spec.medium)
            and routes.straight(u.pos, dest, spec.medium)
            and self._crowded_at(u, spec, dest)
        )

    def _own_building_at(self, routes, dest, medium):
        if not self.arrival.edge or routes.allows(dest, medium):
            return None
        key = routes.solid.get((floor(dest[0]), floor(dest[1])))
        if key is not None and key[0] == self.view.owner:
            return self.own.get(key[1])
        return None

    def _move_evidence(self, u, dest):
        """Capture arrival context of a proposed direct worker move for later re-verification."""
        if self.arrival is None or "arrival" not in getattr(self.view, "modules", ()):
            return ()
        dest = self._canonical_dest(dest)
        if hypot(u.pos[0] - dest[0], u.pos[1] - dest[1]) <= 1e-8:
            return ()
        spec = self.bank.types[u.kind]
        wide, no_trees, narrow = self._arrival_grids()
        building = self._own_building_at(wide, dest, spec.medium)
        if building is None:
            if (self.arrival.radius
                    and 1e-8 < hypot(u.pos[0] - dest[0], u.pos[1] - dest[1]) <= self.arrival.radius * spec.radius
                    and no_trees.allows(dest, spec.medium)
                    and no_trees.straight(u.pos, dest, spec.medium)
                    and not (narrow.allows(dest, spec.medium) and narrow.straight(u.pos, dest, spec.medium))):
                return ("open",)
            return ()
        facing = self.seat.facing or 1
        wide_dest = self._edge_target(wide, building, u.pos, dest, spec.medium, facing)
        narrow_dest = (wide_dest if narrow is wide else
                       self._edge_target(narrow, building, u.pos, dest, spec.medium, facing))
        if wide_dest == narrow_dest:
            return ()
        no_trees_dest = (wide_dest if no_trees is wide else
                         self._edge_target(no_trees, building, u.pos, dest, spec.medium, facing))
        if no_trees_dest != wide_dest:
            return ()
        wide_done = self._endpoint_reached(no_trees, u, spec, wide_dest)
        narrow_done = self._endpoint_reached(narrow, u, spec, narrow_dest)
        if not wide_done and narrow_done:
            return ("edge_tree", wide_dest, narrow_dest)
        if wide_done and not narrow_done:
            return ("edge_open", wide_dest, narrow_dest)
        return ()

    def _arrival_complete(self, u, dest, *, include_arrival, proof=None):
        """True iff World's combat.travel() is provably guaranteed to arrive with zero displacement.

        Reads only this seat's public View, own units/buildings and opening book.
        """
        spec = self.bank.types[u.kind]
        dest = self._canonical_dest(dest)
        if hypot(u.pos[0] - dest[0], u.pos[1] - dest[1]) <= 1e-8:
            return True
        if (not include_arrival or self.arrival is None
                or "arrival" not in getattr(self.view, "modules", ())):
            return False
        wide, no_trees, narrow = self._arrival_grids()
        building = self._own_building_at(wide, dest, spec.medium)
        if building is not None:
            facing = self.seat.facing or 1
            wide_dest = self._edge_target(wide, building, u.pos, dest, spec.medium, facing)
            narrow_dest = (wide_dest if narrow is wide else
                           self._edge_target(narrow, building, u.pos, dest, spec.medium, facing))
            if wide_dest == narrow_dest:
                return self._endpoint_reached(narrow, u, spec, narrow_dest)
            # Only disambiguate a wood node on a building perimeter when this exact move already
            # proved whether that node blocks, no foreign gate interferes, and neither endpoint changed.
            if proof in (("edge_tree", wide_dest, narrow_dest), ("edge_open", wide_dest, narrow_dest)):
                no_trees_dest = (wide_dest if no_trees is wide else
                                 self._edge_target(no_trees, building, u.pos, dest, spec.medium, facing))
                if no_trees_dest == wide_dest:
                    if proof[0] == "edge_tree":
                        return self._endpoint_reached(narrow, u, spec, narrow_dest)
                    return self._endpoint_reached(no_trees, u, spec, wide_dest)
            return False
        if self._endpoint_reached(narrow, u, spec, dest):
            return True
        if proof == ("open",):
            return self._endpoint_reached(no_trees, u, spec, dest)
        return False

    def _prune_stalled_moves(self):
        """Discard prior zero-progress move proofs whose current visible arrival conditions changed."""
        stalled = self.mem.get("stalled_moves")
        if not stalled:
            return
        for uid, (pos, proofs, serial) in list(stalled.items()):
            u = self.own.get(uid)
            if u is None:
                del stalled[uid]
                continue
            valid = {pt: ev for pt, ev in proofs.items()
                     if self._arrival_complete(u, pt, include_arrival=True, proof=ev)}
            if valid:
                if len(valid) != len(proofs):
                    stalled[uid] = (pos, valid, serial)
            else:
                del stalled[uid]
        if not stalled:
            self.mem.pop("stalled_moves", None)

    def _zero_progress_move(self, u, point, stalled):
        """True iff this direct move is provably zero-progress under the current View."""
        if self._arrival_complete(u, point, include_arrival=False):
            return True
        record = stalled.get(u.id)
        if record is None:
            return False
        return self._arrival_complete(u, point, include_arrival=True, proof=record[1].get(point))

    def finish(self, f):
        self.remember_scout_moves()
        self.staff_foundations(f)
        self.mem["remaining"] = self.quoted_stock()
        self.assisted = frozenset()
        claims = {}
        if self.auto_gather:
            self.sync(f)
            sent = self.bank.sent
            previous = self.mem.get("helper_orders", {})
            # A script may turn off allocation by clearing the active shares.
            # The helper must not convert its previous assignments to idle.
            # No weighting instructions at all keep the legacy default plan.
            weights = [f.sn[k] for k in range(117, 121) if k in f.sn]
            allocating = max(weights) > 0 if weights else not self.shares_only
            stalled = self.mem.get("stalled_moves", {})
            reserved_roles = self.approaches | self.scout_orders | self.retreat_orders | self.builder_orders
            released, retained, protected = {}, {}, set()
            for u in self.view.own:
                if not self.bank.types[u.kind].gathers:
                    continue
                if u.id in sent:
                    order = sent[u.id]
                    if (allocating and u.finished and not u.inside and u.id not in reserved_roles
                            and order is not None and order.verb == "move" and order.point is not None
                            and (u.order.verb == "idle" or u.order == previous.get(u.id))
                            and self._zero_progress_move(u, order.point, stalled)):
                        released[u.id] = sent.pop(u.id)
                        if u.order == previous.get(u.id):
                            retained[u.id] = u.order
                    continue
                # With receipts, begin() has already dropped whatever is not the helper's any more.
                if u.order == previous.get(u.id):
                    retained[u.id] = u.order
                elif u.order.verb != "idle":
                    # A manual assignment outlives the scan that issued it.
                    # Never cancel or redirect it to satisfy helper quotas.
                    sent[u.id] = None
                    protected.add(u.id)
            prior = set(sent)
            if allocating:
                if self.shares_only:
                    # The shares are the script's. Which worker takes which site is ours.
                    f.approximate("labor:gatherer-shares")
                self.bank.gather_unassigned()
            self.assisted = frozenset(sent.keys() - prior)
            for actor in protected:
                del sent[actor]
            for actor, order in released.items():
                # Keep the script's move if the worker stayed idle and no gather site was assigned.
                if actor not in sent and actor not in retained:
                    sent[actor] = order
            claims = {actor: sent[actor] for actor in self.assisted if sent[actor] is not None}
            if not self.receipts:
                self.mem["helper_orders"] = retained | claims
        assign(self, f)
        self.reaction_orders = react(self, f)
        if self.receipts:
            # Nothing is the helper's before the World has accepted it. An order that the script
            # repeated and that was never issued (None) takes nothing away from it either.
            sent = self.bank.sent
            claims = {actor: order for actor, order in claims.items() if sent.get(actor) is order}
            host_labor.propose(self.mem, self.view, claims,
                               [actor for actor, order in sent.items() if order and actor not in claims])
        if self.auto_gather:
            sent = self.bank.sent
            reserved_roles = (self.approaches | self.scout_orders | self.retreat_orders
                              | self.builder_orders | self.group_orders.keys()
                              | self.reaction_orders.keys())
            moves = {}
            for actor, order in sent.items():
                if (order is not None and order.verb == "move" and order.point is not None
                        and actor not in reserved_roles and actor in self.own):
                    u = self.own[actor]
                    if u.finished and not u.inside and self.bank.types[u.kind].gathers:
                        moves[actor] = (u.pos, order.point, self._move_evidence(u, order.point))
            host_labor.propose_moves(self.mem, self.view, moves)

    def unique(self, f, token):
        by_civ = self.catalog.unique.get(civ_name(self.scan.civ), {})
        if token in by_civ:
            return by_civ[token]
        raise ScriptError(f"unknown civilization constant {token}")

    def focus(self, f, which=251):
        return self.seat.players.get(f.sn.get(which, -1))

    @property
    def selected(self):
        return self.objects.get(self.mem.get("selected"))

    def invoke(self, f, row, fact):
        op, *a = row
        handler = _DISPATCH.get((fact, op))
        if handler is None:
            raise ScriptError("unknown operation or unsupported position", kind="missing-handler")
        module, width = handler
        if len(a) != width:
            raise ScriptError(f"expected {width} operands, received {len(a)}")
        return module.execute(self, f, op, a)
