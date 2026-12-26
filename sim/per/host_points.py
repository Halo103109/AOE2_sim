"""Points and distances in the space visible to a single script seat."""
from math import dist, floor, hypot

from .host_path import KnownRoutes
from .language import ScriptError
from .targeting import tile


def rounded(x):
    return int(x + .5 if x >= 0 else x - .5)


class Points:
    actions = {"up-add-point": 4, "up-copy-point": 2, "up-get-point": 2,
               "up-set-target-point": 1, "up-set-precise-target-point": 1,
               "up-get-point-distance": 3, "up-bound-point": 2, "up-bound-precise-point": 4,
               "up-cross-tiles": 4, "up-lerp-tiles": 4, "up-lerp-percent": 4, "up-get-path-distance": 3,
               "up-get-point-terrain": 2, "up-get-point-zone": 2, "up-get-point-elevation": 2}
    facts = {"up-point-distance": 4, "up-path-distance": 4, "up-point-explored": 3,
             "up-point-terrain": 3, "up-point-zone": 3, "up-point-elevation": 3}

    def prepare_points(self, f):
        self.known_routes = None    # built by the first path query of this scan
        # Whether the target point was set in this scan from proven map tiles.
        # A point kept from an earlier scan has to be set again to count.
        self.target_tile = False
        self.center = self.grid.width // 2, self.grid.height // 2
        self.extent = self.grid.width, self.grid.height
        tc = min((u for u in self.view.own if u.kind == "town_center" and u.finished),
                 key=lambda u: u.id, default=None)
        self.has_center = tc is not None
        if tc is not None:
            self.mem["last_town_center"] = tile(tc.pos)
        self.seen = self.mem.setdefault("seen", set())
        # Track observations at scan cadence, never use a hidden visibility bitmap.
        for c in self.view.visible:
            self.seen.add(tile(c.pos))
        for u in self.view.own:
            if not u.finished or u.inside:
                continue
            r = self.bank.types[u.kind].sight
            x, y = u.pos
            for i in range(max(0, floor(x-r)), min(self.extent[0], floor(x+r)+1)):
                for j in range(max(0, floor(y-r)), min(self.extent[1], floor(y+r)+1)):
                    if (x-i)**2 + (y-j)**2 <= r*r:
                        self.seen.add((i, j))

    def point(self, f, k):
        i = f.num(k)
        if not i:
            return tile(self.mem["point"])
        return f.get(i), f.get(i+1)

    def destination(self, f, k):
        """SN 292 applies to up-target-point only, never to stored search centers."""
        if not f.num(k):
            return self.mem["point"]
        x, y = self.point(f, k)
        adjust = f.sn.get(292, 0)
        if adjust == 6:
            return x / 100, y / 100
        if adjust == 5:
            return x + .5, y + .5
        if adjust == 0:
            return x, y
        if adjust not in (1, 2, 3, 4):
            raise ScriptError(f"unknown target point adjustment {adjust}")
        f.approximate("point:tile-edge")
        dx, dy = ((0, .5), (.5, 0), (1, .5), (.5, 1))[adjust-1]
        return x+dx, y+dy

    def write(self, f, k, xy, *, tiles=False):
        """Store a pair. tiles: both values are proven map tile coordinates."""
        i = f.key(k)
        f.put(i, xy[0])
        f.put(i+1, xy[1])
        if tiles:
            f.mark_tile(i, 0)
            f.mark_tile(i+1, 1)

    def tiles(self, f, k):
        """Whether a stored pair is proven to hold map tiles. Goal 0 is no stored pair."""
        i = f.num(k)
        return i > 0 and f.tile_pair(i)

    def bound(self, xy, margin=0, scale=1):
        # In precise mode the caller already supplies the margin in
        # hundredths. Scale only the map extents, never the margin again.
        limits = (n*scale-1 for n in self.extent)
        return tuple(max(lo, min(x, edge-lo)) for x, edge in zip(xy, limits)
                     for lo in (min(margin, edge//2),))

    def building_point(self, player, home):
        """Only currently or previously observed buildings of the requested player."""
        if player is None or player == self.view.owner:
            return None
        buildings = (u for u in (*self.view.visible, *self.view.memory)
                     if u.owner == player and self.bank.public_types[u.kind].footprint
                     and self.catalog.classes.get(self.catalog.ids.get(u.kind)) not in (927, 939))
        unit = min(buildings, key=lambda u: (dist(home, u.pos), u.id), default=None)
        return tile(unit.pos) if unit else None

    def reflected(self, pos):
        return tuple(n-1-v for n, v in zip(self.extent, pos))

    def origin(self, f, option):
        if option == 0:
            return self.center
        if option == 7:
            return 0, 0
        if option == 8:
            return self.extent
        if option == 9:
            return self.mem.get("last_town_center", (-1, -1))
        if option == 12:
            return tile(self.selected.pos) if self.selected else (-1, -1)
        if option == 13:
            return tile(self.mem["point"])
        home = self.mem.get("last_town_center", tile(self.seat.home))
        if option in (10, 11):
            owner = self.focus(f, 249 if option == 10 else 251)
            return self.building_point(owner, home) or (-1, -1)
        if option == 3:
            owner = self.focus(f, 249)
            point = self.building_point(owner, home)
            if point is not None:
                f.approximate("point:enemy-offset")
                return self.bound(tuple(v+f.state.random.randint(-8, 8) for v in point))
            option = 1
        if option in (1, 2, 4, 5, 6):
            if not self.has_center:
                return -1, -1
            if option == 2:
                return tuple(0 if v <= (n-1)//2 else n-1 for v, n in zip(home, self.extent))
            if option == 4:
                x, y = home
                return min(((0, y), (x, 0), (self.grid.width-1, y), (x, self.grid.height-1)),
                           key=lambda p: dist(p, home))
            if option == 5:
                # The dividing line between opposing teams is not observable.
                f.approximate("point:team-mirror")
            if option == 6 and any(k != self.view.owner for k in self.view.allies):
                # Never resolve an ally or enemy's hidden start from the referee.
                f.approximate("point:observed-flank")
                allies = [self.reflected(tile(u.pos)) for u in (*self.view.visible, *self.view.memory)
                          if u.owner in self.view.allies and u.kind == "town_center" and u.finished]
                return min([self.reflected(home), *allies], key=lambda p: (dist(p, home), p))
            return self.reflected(home)
        raise ScriptError(f"unimplemented position {option}")

    def path(self, f, point, option):
        obj = self.selected
        if not obj or not self.grid.contains(point):
            return 65535
        if tile(obj.pos) == point:
            return 0
        f.approximate("point:public-path")
        if obj.id < 0:
            medium = "water" if obj.kind == "fish" else "land"
        else:
            medium = self.bank.public_types[obj.kind].medium
        if self.known_routes is None:
            self.known_routes = KnownRoutes(self.view, self.catalog.rules, self.grid)
        length = self.known_routes.distance(
            obj.pos, point, medium, exact=bool(option), facing=self.seat.facing,
            indoors=bool(getattr(obj, "inside", 0) or obj.id > 0 and self.bank.public_types[obj.kind].footprint))
        return 65535 if length is None else rounded(length)

    def execute(self, f, op, a):
        if op == "up-get-point":
            where, goal = a
            if f.num(where) >= 41 and 0 <= f.num(goal) <= 13:
                f.approximate("point:reversed-arguments")
                where, goal = goal, where
            option = f.num(where)
            xy = self.origin(f, option)
            # (-1,-1) reports a missing position. Reading the target point back
            # says no more about its unit than what is known of the target.
            self.write(f, goal, xy, tiles=xy != (-1, -1) and (option != 13 or self.target_tile))
        elif op in ("up-set-target-point", "up-set-precise-target-point"):
            xy = self.point(f, a[0])
            # Store the unchecked pair verbatim. Only a precision-aware
            # consumer (e.g. object data 80) interprets a pair in hundredths.
            # Ordinary resource filters use the stored tile coordinates.
            self.mem["point"] = xy if "precise" in op else self.bound(xy)
            if "precise" in op:
                self.mem["unchecked_point"] = True
                # Documented as identical to up-set-target-point except for the
                # bounds. With a map tile inside them, nothing is left to differ.
                self.target_tile = self.tiles(f, a[0]) and self.bound(xy) == xy
            else:
                self.mem.pop("unchecked_point", None)
                self.target_tile = True
        elif op in ("up-copy-point", "up-bound-point"):
            xy = self.point(f, a[1])
            self.write(f, a[0], self.bound(xy) if "bound" in op else xy, tiles=self.tiles(f, a[1]))
        elif op == "up-bound-precise-point":
            option, margin = f.num(a[1]), f.value(*a[2:])
            if option not in (0, 1):
                raise ScriptError("invalid point precision")
            if margin < 0:
                # Some scripts compare virtual flanks outside the map. This
                # affects arithmetic only. World orders still check map bounds.
                f.approximate("point:expanded-bounds")
            self.write(f, a[0], self.bound(self.point(f, a[0]), margin, 100 if option else 1),
                       tiles=not option and self.tiles(f, a[0]))
        elif op in ("up-add-point", "up-lerp-tiles", "up-cross-tiles", "up-lerp-percent"):
            p, q = self.point(f, a[0]), self.point(f, a[1])
            k = f.value(*a[2:])
            if op == "up-add-point":
                result = tuple(x+k*y for x, y in zip(p, q))
            else:
                dx, dy = q[0]-p[0], q[1]-p[1]
                if op == "up-cross-tiles":
                    dx, dy = -dy, dx
                step = k/100 if op == "up-lerp-percent" else k/(hypot(dx, dy) or 1)
                result = rounded(p[0]+step*dx), rounded(p[1]+step*dy)
            self.write(f, a[0], result)
        else:
            pos = self.point(f, a[0])
            if op.endswith("point-distance"):
                v = rounded(dist(pos, self.point(f, a[1])))
            elif op.endswith("path-distance"):
                v = self.path(f, pos, f.num(a[1]))
            elif op == "up-point-explored":
                v = 15 if self.scan.duc.sight(pos) else 128 if pos in self.seen else 0
            elif not self.grid.contains(pos):
                v = -1
            elif op.endswith("elevation"):
                v = self.grid.elevation(pos)
            elif op.endswith(("zone", "terrain")):
                f.approximate("point:medium-only")
                water = self.grid.allows(pos, "water")
                v = (2 if water else 1) if op.endswith("zone") else int(water)
            else:
                raise ScriptError(f"unimplemented point {op}")
            if op.startswith("up-get-"):
                f.put(f.key(a[-1]), v)
            else:
                return f.test(v, *a[-2:])
        return True
