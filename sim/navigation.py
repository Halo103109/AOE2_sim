"""Optional local invalidation of cached unit paths.

Without this module every change to a seat's known obstacles discards all of that
seat's paths. A distant house then sends an army down another, equally long way.

With it, a new obstacle discards only the paths that still lead through it. Any known
cell that opens may offer a shorter way or reach an unreachable goal, so all paths and
blocked results of the affected medium are planned again. Only the seat's own route
layer is read, never the physical map: an unscouted change leaves no trace here.

The obstacles known at the previous step decide what the next step discards. They are
therefore state: two worlds that look alike now but differ in them can part ways at once.
"""
from math import floor

from .map import SYMBOL, Grid

AFFECTED = "affected_v1"
_MARGIN = 1e-6      # wider than the corner tolerance of Grid.straight


class Navigation:
    def __init__(self, config):
        if set(config) - {"invalidation"} or config.get("invalidation", AFFECTED) != AFFECTED:
            raise ValueError(f"navigation accepts only invalidation={AFFECTED!r}")
        # Seat -> (layer revision, blocked cells) at the last update. The revision only
        # saves a comparison: an unchanged layer revision implies unchanged cells.
        self.seats = {}

    def __deepcopy__(self, memo):
        # Rows are immutable and replaced as a whole, so branches can share them.
        other = object.__new__(type(self))
        memo[id(self)] = other
        other.seats = dict(self.seats)
        return other

    def update(self, w):
        """Once per step, after sight is refreshed and before any movement is planned."""
        for owner, layer in w.routes.items():
            old = self.seats.get(owner)
            if old is not None and old[0] == layer.revision:
                continue
            blocked = layer.forest.union(
                cell for cell, uid in layer.solid.items() if uid not in layer.walkable)
            if old is None:
                self.seats[owner] = layer.revision, blocked
                continue
            before = old[1]
            tiles = {layer.rows[y][x] for x, y in before - blocked}
            media = {medium for medium, symbol in SYMBOL.items() if not tiles.isdisjoint((symbol, "="))}
            self.seats[owner] = layer.revision, blocked
            if media:
                self._reopen(w, owner, media)
            added = blocked - before
            if added:
                self._discard(w, owner, layer, added)

    @staticmethod
    def _reopen(w, owner, media):
        # No counter remains, so histories that end alike have equal checksums. An empty
        # goal also ends a cached "unreachable" result, which has no path to clear.
        for u in w.units.values():
            if u.owner == owner and u.path_goal and w.spec(u).medium in media:
                u.path.clear()
                u.path_goal = ()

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
        """Everything that decides the next update, apart from the world's own state.

        The layer revision is left out: with equal cells it cannot change any result.
        """
        return {"known_blocked": [[owner, sorted(blocked)]
                                  for owner, (_, blocked) in sorted(self.seats.items())]}
