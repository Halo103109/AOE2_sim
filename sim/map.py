"""Tile navigation with continuous travel between waypoints.

Immutable terrain is common knowledge. Buildings are inserted when built. Units
occupy a separate soft-collision layer. No diagonal corner cuts in tile paths.
"""
from __future__ import annotations

from copy import deepcopy
import heapq
from math import floor, hypot, ceil, isfinite, isclose
from .rules import integer

try:
    from .native import current as accelerator
except ModuleNotFoundError as exc:
    # A reduced Python-only distribution may omit the optional package.
    if exc.name != __package__ + ".native":
        raise

    def accelerator():
        return None


def _fell_back(api, reason):
    """Let the active library report how often Python answered in its place."""
    note = getattr(api, "fell_back", None)
    if note is not None:
        note(reason)


CARDINAL = ((1, 0), (0, 1), (-1, 0), (0, -1))
DIAGONAL = ((1, 1), (-1, 1), (-1, -1), (1, -1))
SYMBOL = {"land": ".", "water": "~"}
TILES = frozenset(".~#=")


# Build both terrain masks with one byte translation per cell. Keep the
# overlay sparse when a new structure changes only a few tiles.
_PASSABLE = {name: bytes(int(chr(i) in (symbol, "=")) for i in range(256))
             for name, symbol in SYMBOL.items()}


class Grid:
    # Opt-in fixed-map collision rule, shared without disclosing any positions.
    # Ordinary worlds keep their square footprints and their existing state.
    town_center_core = None
    _courtyards = frozenset()

    def __init__(self, rows, heights=None):
        self.rows = tuple(rows)
        if not self.rows or not self.rows[0] or any(
                not isinstance(row, str) or len(row) != len(self.rows[0]) or set(row) - TILES
                for row in self.rows):
            raise ValueError("map must be rectangular with '.', '~', '#' or '='")
        self.width, self.height = len(self.rows[0]), len(self.rows)
        if heights is None:
            self.heights = tuple((0,) * self.width for _ in range(self.height))
        else:
            if isinstance(heights, (str, bytes)):
                raise ValueError("heights must be a 2D grid of non-negative integers")
            try:
                raw_rows = tuple(heights)
            except TypeError as exc:
                raise ValueError("heights must be a 2D grid of non-negative integers") from exc
            if len(raw_rows) != self.height:
                raise ValueError("heights must match map dimensions")
            parsed = []
            for row in raw_rows:
                if isinstance(row, (str, bytes)):
                    raise ValueError("heights must be a 2D grid of non-negative integers")
                try:
                    values = tuple(integer(v) for v in row)
                except TypeError as exc:
                    raise ValueError("heights must be a 2D grid of non-negative integers") from exc
                if len(values) != self.width:
                    raise ValueError("heights must match map dimensions")
                parsed.append(values)
            self.heights = tuple(parsed)
        self.solid = {}
        self.walkable = set()
        self.forest = frozenset()
        self.revision = 0

    def __deepcopy__(self, memo):
        # Terrain and integer elevations are normalized to tuples at creation.
        # Replacing the forest never changes an existing frozenset. Keep the
        # sparse structure overlays and any additional state branch-local.
        other = object.__new__(type(self))
        memo[id(self)] = other
        for layer in (self.rows, self.heights, self.forest):
            memo[id(layer)] = layer
        other.__dict__ = deepcopy(self.__dict__, memo)
        return other

    @classmethod
    def plain(cls, width, height, *, water_y=None):
        integer(width, 1)
        integer(height, 1)
        if water_y is not None and integer(water_y) > height:
            raise ValueError("shore outside map")
        shore = height if water_y is None else water_y
        return cls(["." * width] * shore + ["~" * width] * (height - shore))

    def contains(self, point):
        return (isinstance(point, (list, tuple)) and len(point) == 2
                and all(type(v) in (int, float) and isfinite(v) for v in point)
                and 0 <= point[0] < self.width and 0 <= point[1] < self.height)

    def elevation(self, point):
        if not self.contains(point):
            raise ValueError("point outside map")
        return self.heights[floor(point[1])][floor(point[0])]

    def set_forest(self, cells):
        """Replace dynamic forest obstacles without touching solid or walkable structures."""
        if isinstance(cells, (str, bytes, dict)):
            raise ValueError("forest cells must be an iterable of (x, y) integer pairs")
        try:
            items = tuple(cells)
        except TypeError as exc:
            raise ValueError("forest cells must be an iterable of (x, y) integer pairs") from exc
        parsed = set()
        for cell in items:
            if not isinstance(cell, (tuple, list)) or len(cell) != 2:
                raise ValueError("each forest cell must be an (x, y) integer pair")
            x, y = cell
            if type(x) is not int or type(y) is not int:
                raise ValueError("forest coordinates must be integers")
            if not (0 <= x < self.width and 0 <= y < self.height):
                raise ValueError("forest cell outside map")
            if self.rows[y][x] != SYMBOL["land"]:
                raise ValueError("forest cell must be on land")
            parsed.add((x, y))
        updated = frozenset(parsed)
        if updated != self.forest:
            self.forest = updated
            self.revision += 1

    def open(self, x, y, medium):
        return (0 <= x < self.width and 0 <= y < self.height
                and self.rows[y][x] in (SYMBOL[medium], "=")
                and (x, y) not in self.forest
                and ((x, y) not in self.solid or self.solid[x, y] in self.walkable
                     or (x, y) in self._courtyards))

    def buildable(self, x, y, medium):
        return (self.open(x, y, medium)
                and self.rows[y][x] == SYMBOL[medium]
                and (x, y) not in self.solid)

    def navigation_mask(self, medium):
        """Dense, row-major equivalent of open() for the optional native engine."""
        width = self.width
        mask = bytearray("".join(self.rows), "ascii").translate(_PASSABLE[medium])
        for (x, y), uid in self.solid.items():
            if (uid not in self.walkable and (x, y) not in self._courtyards
                    and 0 <= x < width and 0 <= y < self.height):
                mask[y * width + x] = 0
        for x, y in self.forest:
            mask[y * width + x] = 0
        return mask

    def allows(self, point, medium):
        return self.open(floor(point[0]), floor(point[1]), medium)

    @staticmethod
    def footprint(point, width):
        """A square width or explicit (width, height), centered on tile edges."""
        width, height = width if isinstance(width, tuple) else (width, width)
        left, top = point[0] - width / 2, point[1] - height / 2
        if left != int(left) or top != int(top):
            raise ValueError("footprint must align with tile edges")
        return tuple((x, y) for y in range(int(top), int(top) + height)
                     for x in range(int(left), int(left) + width))

    def path_tiles(self, point, kind, dimensions):
        """Movement obstruction may be smaller than the reserved building lot."""
        if self.town_center_core and kind == self.town_center_core[0]:
            if dimensions not in (4, (4, 4)):
                raise ValueError("expected a four-tile town center")
            return self.footprint((point[0] + self.town_center_core[1], point[1] - 1), 2)
        return self.footprint(point, dimensions)

    def place(self, point, spec, uid, *, kind=None):
        tiles = self.footprint(point, spec.dimensions)
        if not all(self.buildable(x, y, spec.medium) for x, y in tiles):
            raise ValueError("illegal footprint")
        if self.town_center_core and kind == self.town_center_core[0]:
            core = self.path_tiles(point, kind, spec.dimensions)
            self._courtyards = self._courtyards.union(set(tiles).difference(core))
        for tile in tiles:
            self.solid[tile] = uid
        self.revision += 1

    def remove(self, point, spec):
        tiles = self.footprint(point, spec.dimensions)
        if self._courtyards:
            self._courtyards = self._courtyards.difference(tiles)
        for tile in tiles:
            self.walkable.discard(self.solid.pop(tile))
        self.revision += 1

    def straight(self, a, b, medium):
        """Supercover traversal. Check both neighbors when crossing a corner."""
        x, y = floor(a[0]), floor(a[1])
        ex, ey = floor(b[0]), floor(b[1])
        # Very short checks cost less in Python than crossing the ABI.
        if (api := accelerator()) is not None:
            far = abs(x-ex) + abs(y-ey) > 3
            if far and self.contains(a):
                return api.straight(self, a, b, medium)
            _fell_back(api, "straight_outside" if far else "straight_short")
        dx, dy = b[0] - a[0], b[1] - a[1]
        sx, sy = (1 if dx >= 0 else -1), (1 if dy >= 0 else -1)
        while (x, y) != (ex, ey):
            vx = abs((x + (sx > 0) - a[0]) * dy) if x != ex else float("inf")
            vy = abs((y + (sy > 0) - a[1]) * dx) if y != ey else float("inf")
            # Normalizing a diagonal by a fractional speed changes its final
            # bits. A route and an individual step must agree about corners.
            corner = isclose(vx, vy, rel_tol=1e-12, abs_tol=1e-12)
            if corner and not (self.open(x+sx, y, medium) and self.open(x, y+sy, medium)):
                return False
            if corner or vx < vy:
                x += sx
            if corner or vy < vx:
                y += sy
            if not self.open(x, y, medium):
                return False
        return True

    def point_route(self, start, end, medium, facing, cache):
        """Ordinary point moves in one planning pass, after the straight-line test.

        Python A* reads only the start tile. Its last node, however, is the
        exact order coordinate, including number types in saved replays.
        Each owner has a distinct Grid. Keep the actual layer revision even
        when optional path invalidation normalises a unit's path version.
        """
        if not isinstance(end, tuple):
            return self.route(start, end, medium, 0., facing)
        key = self, self.revision, floor(start[0]), floor(start[1]), end, medium, facing
        path = cache.get(key)
        if path is not None:
            # Unit paths are mutable. [] is a valid cached failure.
            result = list(path)
            if result:
                result[-1] = end
            return result
        path = self.route(start, end, medium, 0., facing)
        if len(cache) < 128 and len(path) <= 512:
            cache[key] = tuple(path)
        return path

    def route(self, start, end, medium, radius, facing=1):
        """A* to any valid cell within reach, including the shore of a water tile."""
        if (api := accelerator()) is not None:
            if self.contains(start):
                path = api.route(self, start, end, medium, radius, facing)
                # A path reaching the goal cell ends in the original order's
                # point. In particular, preserve integer coordinates in replays.
                if path and path[-1] == tuple(end):
                    path[-1] = end
                return path
            _fell_back(api, "route_outside")
        sx, sy = floor(start[0]), floor(start[1])
        ex, ey = floor(end[0]), floor(end[1])
        if not self.open(ex, ey, medium):
            if not radius or not self.around(end, radius+.708, medium):
                return []
        frontier = [(0., 0., sx*facing, sy)]
        via = {(sx, sy): None}
        costs = {(sx, sy): 0.}
        steps = CARDINAL + DIAGONAL
        inf = float("inf")
        while frontier:
            _, score, oriented, y = heapq.heappop(frontier)
            x = oriented*facing
            if costs[x, y] < score:
                continue
            # Only ranged goals need to measure the gap to the cell
            # interior. A zero-radius order must reach its actual tile.
            if radius:
                final = (min(x+.999999, max(x+.000001, end[0])),
                         min(y+.999999, max(y+.000001, end[1])))
            if (x == ex and y == ey) or (radius and hypot(end[0]-final[0], end[1]-final[1]) <= radius):
                cell = (x, y)
                path = []
                while via[cell] is not None:
                    path.append((cell[0] + .5, cell[1] + .5))
                    cell = via[cell]
                path.reverse()
                if (x, y) == (ex, ey):
                    path.append(end)
                elif hypot(end[0] - x - .5, end[1] - y - .5) > radius:
                    path.append(final)
                elif not path:
                    # The center of our current tile is within reach but the actor
                    # isn't necessarily there yet. An empty path would mean blocked.
                    path.append((x+.5, y+.5))
                return path
            for dx, dy in steps:
                nx, ny = x + dx, y + dy
                next_cost = score + (1.41421356237 if dx and dy else 1)
                if next_cost >= costs.get((nx, ny), inf):
                    continue
                if not self.open(nx, ny, medium):
                    continue
                if dx and dy and not (self.open(nx, y, medium) and self.open(x, ny, medium)):
                    continue
                costs[nx, ny] = next_cost
                via[nx, ny] = (x, y)
                h = max(0., hypot(end[0] - nx - .5, end[1] - ny - .5) - radius)
                heapq.heappush(frontier, (next_cost + h, next_cost, nx*facing, ny))
        return []

    def around(self, point, r, medium, avoid=frozenset(), facing=1):
        """Free spawn cells, closest first."""
        x0, y0 = point
        cells = []
        for y in range(max(0, floor(y0-r)), min(self.height, ceil(y0+r))):
            for x in range(max(0, floor(x0-r)), min(self.width, ceil(x0+r))):
                if (x, y) not in avoid and self.open(x, y, medium):
                    d = hypot(x+.5-x0, y+.5-y0)
                    if d <= r:
                        cells.append((d, x+.5, y+.5))
        return [(x,y) for _,x,y in sorted(cells, key=lambda c: (c[0],c[1]*facing,c[2]))]
