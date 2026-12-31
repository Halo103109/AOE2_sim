"""Optional autonomous military reactions and two-point patrols.

All coordinates come from the soldier, its point order or targets already
visible to its owner. The defensive radius is an experiment parameter, not
a measurement of the game's pursuit logic.
"""
from math import dist

from .rules import number

VERBS = frozenset(("stance", "patrol"))
AGGRESSIVE, DEFENSIVE, STAND, PASSIVE = range(4)


def eligible(spec):
    return bool(spec.speed and spec.attack and not spec.footprint
                and not spec.gathers and spec.group != "worker")


class BuildingGuard:
    """Return fixed defenses to guard on loss of a designated player object.

    The caller already lost sight of the target. This check must not learn why.
    The next normal guard scan still checks crew, visibility, range and timing.
    """

    def __init__(self, settings):
        if settings:
            raise ValueError("building_guard takes no settings")

    @staticmethod
    def resumes(u, spec):
        target = u.order.target
        return bool(u.order.verb == "attack" and type(target) is int and target > 0
                    and spec.footprint and not spec.speed and spec.attack and not u.builders_needed)

    def state(self):
        return {}


class Posture:
    def __init__(self, settings):
        if set(settings) - {"defensive_radius"}:
            raise ValueError("unknown posture settings")
        self.radius = number(settings.get("defensive_radius", 5), minimum=.01)
        self.stances = {}
        self.anchors = {}
        self.routes = {}

    def stance(self, u):
        return self.stances.get(u.id, AGGRESSIVE)

    def command(self, w, u, order):
        if not eligible(w.spec(u)):
            return "not_mobile_soldier"
        if order.verb == "stance":
            value = order.target
            if (type(value) is not int or not AGGRESSIVE <= value <= PASSIVE
                    or order.point is not None or order.item):
                return "invalid_stance"
            if self.stance(u) != value:
                self.anchors.pop(u.id, None)
                if value == AGGRESSIVE:
                    self.stances.pop(u.id, None)
                else:
                    self.stances[u.id] = value
            w.event("stance", u.id, stance=value)
            return ""
        if order.target or order.item or not w.grid.contains(order.point):
            return "invalid_destination"
        if order != u.order:
            self.routes[u.id] = u.pos, False
            u.assign(order)
        return ""

    def replaced(self, u, before):
        if u.order != before:
            self.anchors.pop(u.id, None)
            if u.order.verb != "patrol":
                self.routes.pop(u.id, None)

    def remove(self, uid):
        self.stances.pop(uid, None)
        self.anchors.pop(uid, None)
        self.routes.pop(uid, None)

    def settle(self, w):
        # Other systems may board or convert units without a direct command.
        for uid in self.routes.keys() | self.anchors.keys():
            u = w.units.get(uid)
            if not u or u.inside:
                self.routes.pop(uid, None)
                self.anchors.pop(uid, None)
            elif u.order.verb != "patrol":
                self.routes.pop(uid, None)
                if u.order.verb not in ("assault", "idle"):
                    self.anchors.pop(uid, None)

    def destination(self, u):
        origin, back = self.routes[u.id]
        return origin if back else u.order.point

    def arrived(self, w, u):
        if u.id in self.anchors:
            self.anchors.pop(u.id)
            w.event("return_post", u.id, pos=u.pos)
        elif u.order.verb == "patrol":
            origin, back = self.routes[u.id]
            self.routes[u.id] = origin, not back
            w.event("patrol_turn", u.id, pos=u.pos, back=not back)
        u.path.clear()
        u.path_goal = ()
        u.blocked = 0

    def within(self, u, target, shooting):
        if self.stance(u) != DEFENSIVE:
            return True
        # Allow a stationary shot from the post, including long-range weapons.
        at = self.anchors.get(u.id, u.pos)
        if shooting and dist(at, u.pos) <= 1e-8:
            return True
        return dist(at, target.pos) <= self.radius and dist(at, u.pos) <= self.radius

    def pursuing(self, u):
        if self.stance(u) == DEFENSIVE:
            self.anchors.setdefault(u.id, u.pos)

    def state(self):
        return dict(stances=sorted(self.stances.items()), anchors=sorted(self.anchors.items()),
                    routes=sorted(self.routes.items()))
