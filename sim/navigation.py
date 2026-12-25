"""Optional local invalidation of cached unit paths.

Without this module every change to a seat's known obstacles discards all of that
seat's paths. A distant house then sends an army down another, equally long way.

With it, a new obstacle discards only the paths that still lead through it. Any known
cell that opens may offer a shorter way or reach an unreachable goal, so all paths and
blocked results of the affected medium are planned again. Only the seat's own route
layer is read, never the physical map: an unscouted change leaves no trace here.
"""
from math import floor

from .map import SYMBOL, Grid

AFFECTED = "affected_v1"
_MARGIN = 1e-6      # wider than the corner tolerance of Grid.straight


class Navigation:
    def __init__(self, config):
        if set(config) - {"invalidation"} or config.get("invalidation", AFFECTED) != AFFECTED:
            raise ValueError(f"navigation accepts only invalidation={AFFECTED!r}")
        # Seat -> (layer revision, blocked cells, land version, water version).
        self.seats = {}

    def __deepcopy__(self, memo):
        # Rows are immutable and replaced as a whole, so branches can share them.
        other = object.__new__(type(self))
        memo[id(self)] = other
        other.seats = dict(self.seats)
        return other

    def version(self, owner, medium):
        """Stands in for the layer revision in the path keys of this seat."""
        row = self.seats.get(owner)
        return 0 if row is None else row[2 + (medium == "water")]

    def update(self, w):
        """Once per step, after sight is refreshed and before any movement is planned."""
        for owner, layer in w.routes.items():
            old = self.seats.get(owner)
            if old is not None and old[0] == layer.revision:
                continue
            blocked = layer.forest.union(
                cell for cell, uid in layer.solid.items() if uid not in layer.walkable)
            if old is None:
                self.seats[owner] = layer.revision, blocked, 0, 0
                continue
            _, before, land, water = old
            tiles = {layer.rows[y][x] for x, y in before - blocked}
            land += not tiles.isdisjoint((SYMBOL["land"], "="))
            water += not tiles.isdisjoint((SYMBOL["water"], "="))
            self.seats[owner] = layer.revision, blocked, land, water
            added = blocked - before
            if added:
                self._discard(w, owner, layer, added)

    @staticmethod
    def _discard(w, owner, layer, added):
        # An otherwise open map answers "does this segment meet a new obstacle?" with
        # the same corner rule and the same optional native engine as planning itself.
        probe = Grid(("=" * layer.width,) * layer.height)
        probe.solid = dict.fromkeys(added, 0)
        left, right = min(x for x, _ in added) - _MARGIN, max(x for x, _ in added) + 1 + _MARGIN
        top, bottom = min(y for _, y in added) - _MARGIN, max(y for _, y in added) + 1 + _MARGIN

        def meets(a, b):
            return (min(a[0], b[0]) <= right and max(a[0], b[0]) >= left
                    and min(a[1], b[1]) <= bottom and max(a[1], b[1]) >= top
                    and not probe.straight(a, b, "land"))

        for u in w.units.values():
            if u.owner != owner or not u.path:
                continue
            if ((floor(u.x), floor(u.y)) in added
                    or any(meets(a, b) for a, b in zip((u.pos, *u.path), u.path))):
                u.path.clear()
                u.path_goal = ()

    def state(self):
        return {"seats": [[owner, revision, land, water]
                          for owner, (revision, _, land, water) in sorted(self.seats.items())]}
