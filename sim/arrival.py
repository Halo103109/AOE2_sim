"""Optional point arrival for crowded destinations and own solid buildings.

The module has no path planner of its own. A move into a known own building
can end on reachable adjacent ground. A mobile unit can finish just short of
an occupied destination. Neither option changes resource or combat ranges.
"""
from math import dist, floor

from .rules import number


class Arrival:
    def __init__(self, config):
        if set(config) - {"crowding_radii", "building_edge"}:
            raise ValueError("unknown arrival option")
        self.radius = number(config.get("crowding_radii", 0))
        self.edge = config.get("building_edge", False)
        if self.radius > 4 or type(self.edge) is not bool:
            raise ValueError("invalid arrival options")
        self.crowded = self.perimeter = 0

    def endpoint(self, w, u, spec, dest, routes, facing):
        if not self.edge or routes.allows(dest, spec.medium):
            return dest
        building = w.units.get(routes.solid.get((floor(dest[0]), floor(dest[1]))))
        if not building or building.owner != u.owner:
            return dest
        width, height = w.spec(building).dimensions
        if not width:
            return dest
        # Only immediately adjoining cells. Don't jump to the other side of
        # a wall or walk through a foundation. Hold a reachable goal en route.
        x, y = building.pos
        cells = [p for p in routes.around(building.pos, max(width, height)*.71+1, spec.medium, facing=facing)
                 if max(abs(p[0]-x)-width/2, abs(p[1]-y)-height/2) == .5]
        if (u.path_goal and u.path_goal[3] == w.route_version(u.owner, spec.medium)
                and u.path_goal[:2] in cells and u.path):
            return u.path_goal[:2]
        for point in sorted(cells, key=lambda p: (dist(p, u.pos)+dist(p, dest), dist(p, u.pos))):
            if (routes.straight(u.pos, point, spec.medium)
                    or routes.route(u.pos, point, spec.medium, 0, facing)):
                return point
        return dest

    def reached(self, w, u, spec, dest, routes, distance):
        if (not self.radius or not 1e-8 < distance <= self.radius*spec.radius
                or not routes.allows(dest, spec.medium)
                or not routes.straight(u.pos, dest, spec.medium)):
            return False
        for other in w.units.values():
            if other.owner != u.owner or other.id == u.id or other.inside:
                continue
            peer = w.spec(other)
            if (not peer.footprint and peer.medium == spec.medium
                    and dist(other.pos, dest) < peer.radius + spec.radius):
                self.crowded += 1
                return True
        return False

    def state(self):
        return dict(crowded=self.crowded, perimeter=self.perimeter)
