"""Known obstacles for path queries, rebuilt from one seat's own View.

Follows the seat's route layer in World: own, visible and remembered buildings
block, fields do not, and an unlocked own gate is open. Never consults a world,
the placement grid or mobile units.
"""
from math import dist

from ..map import Grid


class KnownRoutes:
    """One sparse overlay per scan, shared by all of its path queries."""

    def __init__(self, view, rules, terrain):
        self.grid = Grid(terrain.rows, terrain.heights)
        if getattr(terrain, "town_center_core", None):
            self.grid.town_center_core = terrain.town_center_core
        # A contact handle can equal an own unit id. Keep the owner in the key.
        # Later owners win a shared cell, as in the world's ordering.
        rows = {((view.owner, u.id), u.kind, u.pos) for u in view.own}
        rows.update(((c.owner, c.id), c.kind, c.pos) for c in (*view.visible, *view.memory))
        for key, kind, pos in sorted(rows):
            spec = rules.types[kind]
            if spec.footprint and kind not in rules.supplies:
                for cell in self.grid.path_tiles(pos, kind, spec.dimensions):
                    self.grid.solid[cell] = key
        # Only finished own gates are listed. Another seat's permission is private.
        relations = getattr(view, "relations", None)
        self.gates = frozenset((view.owner, uid) for uid, locked, _ in relations.gates
                               if not locked) if relations else frozenset()
        self.grid.walkable = self.gates

    def distance(self, start, goal, medium, *, exact, indoors, facing):
        """Length of a known route, or None.

        ``indoors`` starts from a building's center, so its own cells are open.
        Unless ``exact``, arriving next to a building on the goal is enough.
        """
        grid = self.grid
        cells = [start]*indoors + [goal]*(not exact)
        ends = {grid.solid.get((int(x), int(y))) for x, y in cells} - {None}
        opened = self.gates | ends
        if opened != grid.walkable:
            grid.walkable = opened
            grid.revision += 1      # invalidates a cached native mask
        path = grid.route(start, goal, medium, 0 if exact else 2, facing)
        return sum(map(dist, [start, *path[:-1]], path)) if path else None
