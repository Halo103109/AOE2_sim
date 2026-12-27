"""Visibility-dependent path planning and physical passage through dynamic obstacles."""
from __future__ import annotations

from contextlib import contextmanager
from copy import copy
from math import floor


class Passage:
    """One physical map, one last-known route layer per seat.

    A resource is never erased from the lookup just because the stock reached
    zero. A distant player may still know the old tree until it scouts again.
    """
    def __init__(self, grid):
        self.trees = {}       # registered node id -> cell, including depleted sites
        self.remaining = {}   # trees that can still block travel
        self.static = grid.forest
        self.elevated = any(any(row) for row in grid.heights)
        self.physical = {}    # revision-stable snapshots, only for seats with gate rights
        self.grants = {}      # last visible permissions, distinct from remembered routes

    @contextmanager
    def opening_nodes(self, w):
        """Index occupied cells only while a new scenario is laying out resources.

        No player observes this temporary set. Static terrain and the routes
        retain the original frozen forest. Preserve node IDs and revisions.
        """
        self._opening_cells = {(floor(u.x), floor(u.y)) for u in w.units.values() if not u.inside}
        self._opening_cells.update((floor(n.pos[0]), floor(n.pos[1])) for n in w.nodes.values() if n.amount)
        w.grid.forest = set(w.grid.forest)

        def place(**data):
            uid = w.resource(**data)
            node = w.nodes[uid]
            self._opening_cells.add((floor(node.pos[0]), floor(node.pos[1])))
            return uid

        try:
            yield place
        finally:
            w.grid.forest = frozenset(w.grid.forest)
            del self._opening_cells

    def _occupied(self, w, cell):
        if hasattr(self, "_opening_cells"):
            return cell in self._opening_cells
        return (any(not u.inside and (floor(u.x), floor(u.y)) == cell for u in w.units.values())
                or any(n.amount and (floor(n.pos[0]), floor(n.pos[1])) == cell for n in w.nodes.values()))

    def validate(self, w, blocks, kind, pos, medium, farm):
        if type(blocks) is not bool:
            raise ValueError("blocks must be a boolean")
        if not blocks:
            return
        cell = floor(pos[0]), floor(pos[1])
        if (kind != "wood" or farm or medium != "land" or not w.grid.buildable(*cell, medium)
                or self._occupied(w, cell)):
            raise ValueError("a blocking tree needs an empty land tile")

    def register(self, w, node):
        cell = floor(node.pos[0]), floor(node.pos[1])
        self.remaining[node.id] = self.trees[node.id] = cell
        # validate() already excluded all non-land cells, duplicates and overlaps.
        if hasattr(self, "_opening_cells"):
            w.grid.forest.add(cell)
        else:
            w.grid.forest = w.grid.forest.union((cell,))
        w.grid.revision += 1

    def harvested(self, w):
        if not self.remaining:
            return
        cleared = [uid for uid in self.remaining if not w.nodes[uid].amount]
        if cleared:
            for uid in cleared:
                cell = self.remaining.pop(uid)
                w.event("tree_cleared", 0, target=uid, cell=cell)
            w.grid.set_forest(self.static.union(self.remaining.values()))

    def update(self, w, owner, mapped, seen):
        """Call after updating the seat's remembered contacts and resources."""
        routes, p = w.routes[owner], w.players[owner]
        if self.trees or self.static:
            known = {self.trees[uid] for uid, row in p.resources.items()
                     if uid in self.trees and row[3]}
            # Unharvestable trees placed directly on the initial Grid never
            # appear in the resource ledger. Discover them at tile centers.
            known.update((x, y) for x, y in self.static
                         if (x, y) in routes.forest or seen(owner, (x + .5, y + .5)))
            if known != routes.forest:
                routes.set_forest(known)
        relations = w.systems.relations if w.systems is not None else None
        if not relations or not relations.gates:
            return
        # Never learn a change of permission by querying fogged gates. A unit
        # reaching a remembered gate will see it before crossing its footprint.
        visible, remembered = set(), set()
        for uid, kind, _ in mapped:
            if kind in relations.gates:
                if uid >> 32 == owner or uid in p.visible:
                    if relations.passable(w, owner, uid):
                        visible.add(uid)
                elif uid in routes.walkable:
                    remembered.add(uid)
        permitted = visible | remembered
        if permitted != routes.walkable:
            routes.walkable = permitted
            routes.revision += 1

        if not visible:
            self.grants.pop(owner, None)
            self.physical.pop(owner, None)
        elif self.grants.get(owner) != visible:
            self.grants[owner] = visible
            self.physical.pop(owner, None)

    def travel_grid(self, grid, owner):
        """See same-tick terrain changes without refreshing a seat's frozen sight."""
        grants = self.grants.get(owner)
        if not grants:
            return grid
        layer = self.physical.get(owner)
        if layer is None or layer.revision != grid.revision:
            # A build order can place a new foundation between sight and motion.
            # A shared mutable solid dict would invalidate cached native masks
            # while the old layer still advertised its previous revision.
            layer = copy(grid)
            layer.solid = grid.solid.copy()
            layer.walkable = grid.walkable | grants
            self.physical[owner] = layer
        return layer

    def state(self, w):
        extra = {}
        if w.grid.town_center_core:
            extra["town_center_core"] = w.grid.town_center_core
        if self.elevated:
            extra["elevation"] = w.grid.heights
        if self.static or self.trees or w.grid.forest:
            extra["forest"] = dict(static=sorted(self.static), trees=sorted(self.trees.items()),
                                   blocking=sorted(w.grid.forest),
                                   known={k: sorted(g.forest) for k, g in w.routes.items()})
        gates = {k: sorted(g.walkable) for k, g in w.routes.items() if g.walkable}
        if gates:
            extra["gate_memory"] = gates
        return extra
