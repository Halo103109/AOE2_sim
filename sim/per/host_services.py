"""Seat-local operations. The offline population experiment adds only per-enemy totals."""
from __future__ import annotations

from math import dist, floor, hypot, isclose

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
        if self.bank.book.get("script_gaia_counts"):
            self.gaia_limits = dict(controller.gaia_limits)
        self.focus_zero_valid = controller.support.book.get("script_focus_zero_valid") is True
        self.taunts = controller.taunts
        self.constants = self.catalog.constants | {"max-players": max(self.seat.players)} | controller.constants
        # PER checks line availability before numeric lookup. Let those checks
        # see the same registered line as Frame.num, for this seat only.
        local = self.catalog.unique.get(civ_name(scan.civ), {})
        line = local.get("my-unique-unit-line")
        ranks = self.catalog.lines.get(line, ())
        if ranks and ranks[0] == local.get("my-unique-unit"):
            self.constants.setdefault("my-unique-unit-line", line)
        self.allow_approximate = controller.allow_approximate
        self.auto_gather = controller.auto_gather
        self.shares_only = controller.shares_only
        self.batch_misses = controller.batch_misses
        # Books with gather_access, and auto_gather="shares" on any book, direct workers by receipts.
        # Legacy books with auto_gather=True/False keep their old bookkeeping.
        self.receipts = controller.labor_receipts
        # Only a direct point move from this scan can surrender its reservation.
        retry_board = controller.support.book.get("script_board_after_arrival", False)
        self._point_moves = {} if retry_board and self.allow_approximate else None
        systems = controller.support.book.get("systems")
        self.arrival = (Arrival({} if systems["arrival"] is None else systems["arrival"])
                        if isinstance(systems, dict) and "arrival" in systems else None)
        self._relations_known = isinstance(systems, dict) and "relations" in systems
        relations_cfg = (systems.get("relations") or {}) if self._relations_known else {}
        self._gate_kinds = frozenset(relations_cfg.get("gates", ("gate",)))
        # Rebuilt per scan, never shared with current-sight searches or orders.
        self._explored_counts = {} if self.bank.book.get("script_explored_counts") else None
        self.enemy_population = None
        self._wood_nodes_cache = None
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
        direct = controller.support.book.get("script_farm_counts", False)
        idle = controller.support.book.get("script_idle_farm_counts", False)
        self.spent_search = controller.support.book.get("script_spent_farm_search", False)
        self.site_renewal = controller.support.book.get("script_farm_site_renewal", False)
        sites = self.spent_search or self.site_renewal
        spent = self.visible_spent_farms() if direct or idle or sites else ()
        self.spent_farms = spent if direct else ()
        self.idle_spent_farms = spent if idle else ()
        self.spent_sites = ()
        if sites and spent:
            busy = {u.order.target for u in self.view.own if u.order.verb in ("finish", "repair")}
            self.spent_sites = tuple(
                u for u in self.bank.by_type["farm"] if u.id in spent and u.id not in busy
                and u.resource_id not in self.bank.claims and self.bank.known[u.resource_id][4] == "land"
            )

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
        if self.bank.book.get("script_seen_unit_count"):
            self.remember_unit_handles()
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

    def _wood_nodes(self):
        """Map land '.' cell -> sorted tuple of (hid, source) for currently living known wood nodes."""
        if self._wood_nodes_cache is None:
            farms = {u.resource_id for u in self.view.own if u.resource_id}
            sources = dict(getattr(self.view, "harvest_sources", ()))
            by_cell = {}
            for hid, kind, (x, y), amount, on, _ in self.view.resources:
                if kind == "wood" and amount and on == "land" and hid not in farms:
                    cell = (floor(x), floor(y))
                    if self.grid.rows[cell[1]][cell[0]] == ".":
                        by_cell.setdefault(cell, []).append((hid, sources.get(hid, "")))
            self._wood_nodes_cache = {cell: tuple(sorted(nodes)) for cell, nodes in by_cell.items()}
        return self._wood_nodes_cache

    def _wood_identities(self, cells=None):
        """Sorted tuple of ((cx, cy), hid, source) for living land wood nodes on ``cells`` (or all)."""
        wood = self._wood_nodes()
        if cells is None:
            return tuple(sorted((cell, hid, src) for cell, nodes in wood.items() for hid, src in nodes))
        return tuple(sorted((cell, hid, src) for cell in cells for hid, src in wood.get(cell, ())))

    @staticmethod
    def _straight_cells(a, b):
        """Exact cells inspected by Grid.allows(b) and Grid.straight(a, b)."""
        x, y = floor(a[0]), floor(a[1])
        ex, ey = floor(b[0]), floor(b[1])
        cells = {(ex, ey)}
        dx, dy = b[0] - a[0], b[1] - a[1]
        sx, sy = (1 if dx >= 0 else -1), (1 if dy >= 0 else -1)
        while (x, y) != (ex, ey):
            vx = abs((x + (sx > 0) - a[0]) * dy) if x != ex else float("inf")
            vy = abs((y + (sy > 0) - a[1]) * dx) if y != ey else float("inf")
            corner = isclose(vx, vy, rel_tol=1e-12, abs_tol=1e-12)
            if corner:
                cells.add((x + sx, y))
                cells.add((x, y + sy))
            if corner or vx < vy:
                x += sx
            if corner or vy < vx:
                y += sy
            cells.add((x, y))
        return cells

    def _move_context(self, u, spec):
        return (
            u.kind,
            spec.medium,
            spec.radius,
            self.view.age,
            tuple(self.view.techs),
            tuple(getattr(self.view, "modules", ())),
        )

    def _building_signature(self, building):
        return (
            building.id,
            building.kind,
            building.pos,
            building.finished,
            self.bank.types[building.kind].dimensions,
        )

    @staticmethod
    def _layer_signature(wide, no_trees):
        return (
            tuple(sorted(no_trees.solid.items())),
            tuple(sorted(no_trees.walkable)),
            tuple(sorted(wide.walkable - no_trees.walkable)),
        )

    def _grid_with_forest(self, base, cells):
        if not cells:
            return base
        layer = Grid(self.grid.rows, self.grid.heights)
        layer.solid = dict(base.solid)
        layer.walkable = set(base.walkable)
        layer.set_forest(cells)
        return layer

    def _arrival_grids(self):
        """Public route layers (wide, no_trees, narrow) for arrival re-verification.

        - ``wide``: only certain obstacles (own buildings, non-gate foreign buildings, locked own gates).
        - ``no_trees``: ``wide`` with foreign gates closed (wood nodes still open).
        - ``narrow``: ``no_trees`` with known living land wood nodes treated as blocking trees.
        """
        if self._arrival_grids_cache is None:
            no_trees = KnownRoutes(self.view, self.catalog.rules, self.grid).grid
            narrow = self._grid_with_forest(no_trees, self._wood_nodes().keys())
            relations = getattr(self.view, "relations", None)
            foreign_gates = set()
            if relations is not None:
                gate_names = set(self._gate_kinds)
                gate_names.update(
                    self.own[uid].kind for uid, _, _ in relations.gates if uid in self.own
                )
                for c in (*self.view.visible, *self.view.memory):
                    if not self.catalog.rules.types[c.kind].footprint:
                        continue
                    if (c.kind in gate_names
                            or (not self._relations_known and c.kind not in self.catalog.rules.supplies)):
                        foreign_gates.add((c.owner, c.id))
            if foreign_gates:
                wide = Grid(self.grid.rows, self.grid.heights)
                wide.solid = dict(no_trees.solid)
                wide.walkable = set(no_trees.walkable) | foreign_gates
            else:
                wide = no_trees
            self._arrival_grids_cache = (wide, no_trees, narrow)
        return self._arrival_grids_cache

    def _edge_candidates(self, routes, building, u_pos, dest, medium, facing):
        width, height = self.bank.types[building.kind].dimensions
        if not width:
            return []
        x, y = building.pos
        cells = [p for p in routes.around(building.pos, max(width, height) * .71 + 1,
                                          medium, facing=facing)
                 if max(abs(p[0] - x) - width / 2, abs(p[1] - y) - height / 2) == .5]
        return sorted(cells, key=lambda p: (dist(p, u_pos) + dist(p, dest), dist(p, u_pos)))

    def _edge_target(self, routes, building, u_pos, dest, medium, facing):
        for point in self._edge_candidates(routes, building, u_pos, dest, medium, facing):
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
        if routes.allows(dest, medium):
            return None
        key = routes.solid.get((floor(dest[0]), floor(dest[1])))
        if key is not None and key[0] == self.view.owner:
            return self.own.get(key[1])
        return None

    def _move_evidence(self, u, dest):
        """Capture arrival context of a proposed direct worker move for later re-verification.

        Proofs bind the exact currently visible resource/node identities (seat-local handles,
        cells, harvest sources), blocking class, own building identity, route layer, and era/tech
        context so resource replacement or obstacle changes never reuse stale endpoints.
        """
        if self.arrival is None or "arrival" not in getattr(self.view, "modules", ()):
            return ()
        dest = self._canonical_dest(dest)
        if hypot(u.pos[0] - dest[0], u.pos[1] - dest[1]) <= 1e-8:
            return ()
        spec = self.bank.types[u.kind]
        wide, no_trees, narrow = self._arrival_grids()
        context = self._move_context(u, spec)
        building = self._own_building_at(wide, dest, spec.medium) if self.arrival.edge else None
        if building is None:
            if self._endpoint_reached(narrow, u, spec, dest):
                return ("direct", 2, context, None)
            if self._endpoint_reached(no_trees, u, spec, dest):
                open_wood = self._wood_identities(self._straight_cells(u.pos, dest))
                if open_wood:
                    return ("open", 2, context, open_wood)
            return ()
        facing = self.seat.facing or 1
        wide_dest = self._edge_target(wide, building, u.pos, dest, spec.medium, facing)
        narrow_dest = (wide_dest if narrow is wide else
                       self._edge_target(narrow, building, u.pos, dest, spec.medium, facing))
        b_sig = self._building_signature(building)
        if wide_dest == narrow_dest:
            if self._endpoint_reached(narrow, u, spec, narrow_dest):
                return ("direct", 2, context, b_sig)
            return ()
        no_trees_dest = (wide_dest if no_trees is wide else
                         self._edge_target(no_trees, building, u.pos, dest, spec.medium, facing))
        if no_trees_dest != wide_dest:
            return ()
        skipped = []
        for point in self._edge_candidates(wide, building, u.pos, dest, spec.medium, facing):
            if point == narrow_dest:
                break
            if wide.straight(u.pos, point, spec.medium) or wide.route(u.pos, point, spec.medium, 0, facing):
                skipped.append(point)
        if not skipped or skipped[0] != wide_dest:
            return ()
        wide_done = self._endpoint_reached(no_trees, u, spec, wide_dest)
        narrow_done = self._endpoint_reached(narrow, u, spec, narrow_dest)
        if not wide_done and narrow_done:
            if any(self._endpoint_reached(wide, u, spec, p) for p in skipped):
                return ()
            if wide is not no_trees:
                wide_with_trees = self._grid_with_forest(wide, narrow.forest)
                if self._edge_target(wide_with_trees, building, u.pos, dest, spec.medium, facing) != narrow_dest:
                    return ()
            wood = self._wood_nodes()
            proven_cells = []
            all_individual = True
            for p in skipped:
                cell = (floor(p[0]), floor(p[1]))
                nodes = wood.get(cell, ())
                if len(nodes) == 1:
                    without_cell = self._grid_with_forest(no_trees, narrow.forest - {cell})
                    if (without_cell.straight(u.pos, p, spec.medium)
                            or without_cell.route(u.pos, p, spec.medium, 0, facing)):
                        proven_cells.append((cell, nodes[0][0], nodes[0][1]))
                        continue
                all_individual = False
                break
            if all_individual and proven_cells:
                return ("edge_tree", 2, "cells", context, b_sig, wide_dest, narrow_dest,
                        tuple(sorted(proven_cells)))
            return ("edge_tree", 2, "layer", context, b_sig, wide_dest, narrow_dest,
                    self._layer_signature(wide, no_trees), self._wood_identities())
        if wide_done and not narrow_done:
            if (any(self._endpoint_reached(wide, u, spec, p) for p in skipped[1:])
                    or self._endpoint_reached(wide, u, spec, narrow_dest)):
                return ()
            open_wood = self._wood_identities(self._straight_cells(u.pos, wide_dest))
            if open_wood:
                return ("edge_open", 2, context, b_sig, wide_dest, narrow_dest, open_wood)
        return ()

    def _arrival_complete(self, u, dest, *, include_arrival, proof=None):
        """True iff World's combat.travel() is provably guaranteed to arrive with zero displacement.

        Reads only this seat's public View, own units/buildings and opening book. Legacy or
        unbound proofs are refused explicitly so the script's move is preserved.
        """
        spec = self.bank.types[u.kind]
        dest = self._canonical_dest(dest)
        if hypot(u.pos[0] - dest[0], u.pos[1] - dest[1]) <= 1e-8:
            return True
        if (not include_arrival or self.arrival is None
                or "arrival" not in getattr(self.view, "modules", ())):
            return False
        if proof is not None:
            if not (isinstance(proof, tuple) and len(proof) >= 4
                    and proof[0] in ("direct", "open", "edge_tree", "edge_open") and proof[1] == 2):
                return False
        wide, no_trees, narrow = self._arrival_grids()
        context = self._move_context(u, spec)
        building = self._own_building_at(wide, dest, spec.medium) if self.arrival.edge else None
        if building is not None:
            facing = self.seat.facing or 1
            wide_dest = self._edge_target(wide, building, u.pos, dest, spec.medium, facing)
            narrow_dest = (wide_dest if narrow is wide else
                           self._edge_target(narrow, building, u.pos, dest, spec.medium, facing))
            b_sig = self._building_signature(building)
            if wide_dest == narrow_dest:
                if proof is None:
                    return self._endpoint_reached(narrow, u, spec, narrow_dest)
                if proof[0] == "direct" and len(proof) == 4:
                    _, _, old_ctx, old_bsig = proof
                    return (old_ctx == context and old_bsig == b_sig
                            and self._endpoint_reached(narrow, u, spec, narrow_dest))
                return False
            if proof is None or proof[0] not in ("edge_tree", "edge_open"):
                return False
            no_trees_dest = (wide_dest if no_trees is wide else
                             self._edge_target(no_trees, building, u.pos, dest, spec.medium, facing))
            if no_trees_dest != wide_dest:
                return False
            if proof[0] == "edge_tree":
                if len(proof) == 8 and proof[2] == "cells":
                    _, _, _, old_ctx, old_bsig, old_wide, old_narrow, proven_cells = proof
                    if (old_ctx != context or old_bsig != b_sig
                            or old_wide != wide_dest or old_narrow != narrow_dest
                            or not proven_cells):
                        return False
                    wood = self._wood_nodes()
                    if not all((hid, src) in wood.get(cell, ()) for cell, hid, src in proven_cells):
                        return False
                    proven_wide = self._grid_with_forest(wide, {cell for cell, _, _ in proven_cells})
                    if self._edge_target(proven_wide, building, u.pos, dest, spec.medium, facing) != narrow_dest:
                        return False
                    return self._endpoint_reached(narrow, u, spec, narrow_dest)
                if len(proof) == 9 and proof[2] == "layer":
                    _, _, _, old_ctx, old_bsig, old_wide, old_narrow, old_layer, old_wood = proof
                    if (old_ctx != context or old_bsig != b_sig
                            or old_wide != wide_dest or old_narrow != narrow_dest
                            or not old_wood):
                        return False
                    if self._layer_signature(wide, no_trees) != old_layer:
                        return False
                    if not set(old_wood) <= set(self._wood_identities()):
                        return False
                    if wide is not no_trees:
                        wide_with_trees = self._grid_with_forest(wide, narrow.forest)
                        if (self._edge_target(wide_with_trees, building, u.pos, dest, spec.medium, facing)
                                != narrow_dest):
                            return False
                    return self._endpoint_reached(narrow, u, spec, narrow_dest)
                return False
            if len(proof) == 7:
                _, _, old_ctx, old_bsig, old_wide, old_narrow, proven_open = proof
                if (old_ctx != context or old_bsig != b_sig
                        or old_wide != wide_dest or old_narrow != narrow_dest
                        or not proven_open):
                    return False
                current_open = self._wood_identities(self._straight_cells(u.pos, wide_dest))
                if not set(current_open) <= set(proven_open):
                    return False
                return self._endpoint_reached(no_trees, u, spec, wide_dest)
            return False
        if proof is None:
            return self._endpoint_reached(narrow, u, spec, dest)
        if proof[0] == "direct" and len(proof) == 4:
            _, _, old_ctx, old_bsig = proof
            return (old_ctx == context and old_bsig is None
                    and self._endpoint_reached(narrow, u, spec, dest))
        if proof[0] == "open" and len(proof) == 4:
            _, _, old_ctx, proven_open = proof
            if old_ctx != context or not proven_open:
                return False
            current_open = self._wood_identities(self._straight_cells(u.pos, dest))
            if not set(current_open) <= set(proven_open):
                return False
            return self._endpoint_reached(no_trees, u, spec, dest)
        return False

    def _prune_stalled_moves(self):
        """Discard prior zero-progress move proofs whose current visible arrival conditions changed."""
        stalled = self.mem.get("stalled_moves")
        if not stalled:
            return
        if not isinstance(stalled, dict):
            self.mem.pop("stalled_moves", None)
            return
        for uid, entry in list(stalled.items()):
            if not (isinstance(entry, tuple) and len(entry) == 3 and isinstance(entry[1], dict)):
                del stalled[uid]
                continue
            pos, proofs, serial = entry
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
        if not (isinstance(record, tuple) and len(record) == 3 and isinstance(record[1], dict)):
            return False
        return self._arrival_complete(u, point, include_arrival=True, proof=record[1].get(point))

    def _blocked_worker_move(self, u):
        """Only reconsider an exact move this script still owns, after a motionless step."""
        # begin() already checked the latest command serial and discarded moving workers.
        watch = self.mem.get("move_watch", {}).get(u.id)
        if (not watch or u.order.verb != "move" or u.order.point is None
                or u.pos != watch[0] or u.order.point != watch[1] or self.view.tick <= watch[2][1]
                or (self.arrival and self.arrival.edge)
                or (not self.arrival and "arrival" in getattr(self.view, "modules", ()))):
            return False
        dest = self._canonical_dest(u.order.point)
        routes = self._arrival_grids()[0]
        building = self._own_building_at(routes, dest, self.bank.types[u.kind].medium)
        return bool(building and building.finished and building.kind not in self._gate_kinds)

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
            blocked = set()
            released, retained, protected = {}, {}, set()
            for u in self.view.own:
                if not self.bank.types[u.kind].gathers:
                    continue
                if (allocating and weights and self.allow_approximate and self.bank.reach
                        and u.id not in reserved_roles and u.id not in sent
                        and self._blocked_worker_move(u)):
                    # A carrier first needs a real trip to an accessible drop-off.
                    if not u.cargo:
                        blocked.add(u.id)
                        continue
                    if self.bank.reach.unloading(u, self.view.own):
                        self.bank.send(u, "drop")
                        blocked.add(u.id)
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
            prior = set(sent) - blocked
            if allocating:
                if self.shares_only:
                    # The shares are the script's. Which worker takes which site is ours.
                    f.approximate("labor:gatherer-shares")
                self.bank.gather_unassigned()
            for actor in blocked:
                # Never cancel a live order just because the helper found no gather site.
                proposal = sent.get(actor)
                if proposal and proposal.verb in ("gather", "drop"):
                    f.approximate("labor:own-building-blocked-move")
                else:
                    sent.pop(actor, None)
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
