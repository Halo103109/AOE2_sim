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


def can_reply(spec):
    return (eligible(spec) and spec.projectile and spec.group in ("archer", "skirmisher", "cavalry_archer"))


def advancing(u, point):
    """The move must still lead toward this contact, both at release and when aiming."""
    dx, dy = u.order.point[0] - u.x, u.order.point[1] - u.y
    return dx * (point[0] - u.x) + dy * (point[1] - u.y) > 1e-8


class BuildingGuard:
    """Return fixed defenses to guard on loss of a designated player object.

    The default trigger is loss of sight without learning why. An optional
    castle check also recognizes an observed exit from maximum range.
    The next guard scan still checks crew, visibility, range and timing.
    """

    def __init__(self, settings):
        if set(settings) - {"castle_retarget"} or type(settings.get("castle_retarget", False)) is not bool:
            raise ValueError("invalid building_guard settings")
        self.castle_retarget = settings.get("castle_retarget", False)

    @staticmethod
    def resumes(u, spec):
        target = u.order.target
        return bool(u.order.verb == "attack" and type(target) is int and target > 0
                    and spec.footprint and not spec.speed and spec.attack and not u.builders_needed)

    def departed(self, u, target, spec, distance):
        """A castle had a firing solution and the designated unit just left maximum range."""
        return (self.castle_retarget and u.kind == "castle" and self.resumes(u, spec)
                and u.aiming == target.id == u.order.target and distance > spec.reach + 1e-8)

    def state(self):
        return {"castle_retarget": True} if self.castle_retarget else {}


class Posture:
    def __init__(self, settings):
        if set(settings) - {"defensive_radius", "return_fire"}:
            raise ValueError("unknown posture settings")
        self.return_fire = settings.get("return_fire", False)
        if type(self.return_fire) is not bool:
            raise ValueError("return_fire must be boolean")
        # One outstanding response per mover. Store only its seat's observed handles.
        self.replies = {}
        self.radius = number(settings.get("defensive_radius", 5), minimum=.01)
        self.stances = {}
        self.anchors = {}
        self.routes = {}

    def launch(self, w, source, victim, spec):
        """An observed hostile release, independent of the projectile's future hit or miss."""
        if (not self.return_fire or not spec.projectile or victim.order.verb != "move"
                or self.stance(victim) == PASSIVE or w.allied(source.owner, victim.owner)):
            return
        if not can_reply(w.spec(victim)):
            return
        p = w.players[victim.owner]
        if source.id not in p.visible or not advancing(victim, p.memory[source.id].pos):
            return
        self.replies.setdefault(victim.id, set()).add(p.handles[source.id])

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
                if value == PASSIVE:
                    self.replies.pop(u.id, None)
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
            self.replies.pop(u.id, None)
            self.anchors.pop(u.id, None)
            if u.order.verb != "patrol":
                self.routes.pop(u.id, None)

    def remove(self, uid):
        self.replies.pop(uid, None)
        self.stances.pop(uid, None)
        self.anchors.pop(uid, None)
        self.routes.pop(uid, None)

    def settle(self, w):
        # Other systems may board or convert units without a direct command.
        for uid in tuple(self.replies):
            u = w.units.get(uid)
            if u is None or u.inside or u.order.verb != "move":
                self.replies.pop(uid)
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
        state = dict(stances=sorted(self.stances.items()), anchors=sorted(self.anchors.items()),
                     routes=sorted(self.routes.items()))
        if self.return_fire:
            state["replies"] = [[uid, sorted(row)] for uid, row in sorted(self.replies.items())]
        return state
