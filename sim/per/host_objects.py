"""Seat-local object identities and the public subset of object-data queries."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from math import dist, floor

from ..model import Order
from ..rules import producers
from .host_catalog import RES
from .host_points import rounded
from .language import ScriptError
from .targeting import tile

_GET = {"up-set-target-by-id": 2, "up-set-target-object": 3, "up-get-object-data": 2,
        "up-get-object-type-data": 4, "up-get-object-target-data": 2}
_NODE = {"food": (59, 907), "wood": (349, 915), "stone": (102, 908), "gold": (66, 932),
         "fish": (53, 933)}
# Explicit source names are opt-in. The controller cannot infer wildlife from
# resource quantity or from a position that has not yet been seen.
_SOURCE = {"berry": (59, 907), "herd": (594, 958), "sheep": (594, 958),
           "deer": (65, 909), "boar": (48, 910), "farm": (50, 949),
           "fish_trap": (199, 933)}
NODE_CODES = frozenset(code for item in (*_NODE.values(), *_SOURCE.values()) for code in item)
_FOOD = {973: (958,), 974: (907,), 975: (949,), 976: (909, 910), 977: (933, 905)}
_ACT = {"attack": 600, "finish": 602, "build": 602, "gather": 609, "move": 610,
        "repair": 618, "train": 619}


@dataclass(frozen=True)
class Node:
    id: int
    kind: str
    pos: tuple
    hp: int
    owner: int = 0
    finished: bool = True
    source: str = ""
    seen: int = 0
    live: bool | None = None
    destination: tuple | None = None

    @property
    def order(self):
        return Order(self.id, "idle" if self.destination is None else "move", point=self.destination)

    @property
    def shape(self):
        if self.kind == "food" and self.source == "hunt":
            # The generic harvest source does not specify deer versus boar.
            return -1, -1
        if self.kind in ("food", "fish") and self.source in _SOURCE:
            return _SOURCE[self.source]
        return _NODE[self.kind]

    def resource(self, code):
        if code == -1:
            return True
        if code in range(4):
            return self.kind == RES[code] or code == 0 and self.kind == "fish"
        if code in range(4, 8):
            return self.source in {4: ("deer", "boar", "hunt"), 5: ("boar",),
                                   6: ("deer",), 7: ("boar",)}[code]
        return code in self.shape or (code == 905 and self.kind == "fish")

    def worker(self, code):
        return self.shape[1] in _FOOD[code] or (code == 976 and self.source == "hunt")



def owner(u, local):
    return getattr(u, "owner", local)


def status(u):
    if isinstance(u, Node):
        if u.live is not None:
            return 2 if u.live else 5
        return 2 if u.kind == "wood" or u.source in ("herd", "sheep", "hunt", "deer", "boar") else 3
    return 2 if u.finished else 0


class Objects:
    facts = {**_GET, "up-object-data": 3, "up-object-target-data": 3,
             "up-object-type-data": 5}
    actions = _GET

    def prepare_objects(self, f):
        # In the same View an Own.id, a Contact handle and a resource ID can
        # occupy overlapping numeric ranges. Retain their namespace as well.
        sources = dict(getattr(self.view, "harvest_sources", ()))
        # A field also has a supply handle. It is not an extra Gaia bush.
        fields = {u.resource_id: u.kind for u in self.view.own if u.resource_id}
        self.has_livestock = hasattr(self.view, "livestock")
        livestock = {i: (who, alive, point) for i, who, alive, point in getattr(self.view, "livestock", ())}
        self.supply = {}
        for i, kind, pos, amount, medium, seen in self.view.resources:
            who, live, point = livestock.get(i, (0, None, None))
            source = "herd" if i in livestock else fields.get(i, sources.get(i, ""))
            self.supply[i] = Node(i, "fish" if medium == "water" else kind, pos, amount, owner=who,
                                  source=source, seen=seen, live=live, destination=point)
        # The final resource field is a last-seen timestamp, not a boolean.
        # Only a currently observed target may enter direct object lists.
        self.nodes = tuple(n for n in self.supply.values() if n.id not in fields and n.hp > 0
                           and n.seen == self.view.tick)
        # Target workload is inbound. An object's own move or production
        # queue does not constitute another worker being assigned to it.
        self.assignments = Counter(
            self.bank.fields[u.order.target].id
            if u.order.verb == "gather" and u.order.target in fields else u.order.target
            for u in self.view.own if u.order.verb in ("gather", "finish", "repair"))
        self.activity = {(player, key): (moved, count, percent)
                         for player, key, moved, count, percent in getattr(self.view, "activity", ())}
        self.handles = self.mem.setdefault("handles", {})
        self.objects = {}
        for u in (*self.view.own, *self.view.visible, *self.nodes):
            # A captured animal keeps its resource handle across changes of ownership.
            key = (0 if isinstance(u, Node) else owner(u, self.view.owner)), u.id
            self.objects[self.handles.setdefault(key, len(self.handles)+1)] = u
        self.flags = self.mem.setdefault("flags", {})
        self.groups = self.mem.setdefault("groups", {})
        self.poses = self.mem.setdefault("poses", {})

    def handle(self, u):
        return self.handles[0 if isinstance(u, Node) else owner(u, self.view.owner), u.id]

    def current_target(self, u):
        if not hasattr(u, "order"):
            return None
        order = u.order
        if order.verb == "attack":
            return next((c for c in self.view.visible if c.id == order.target), None)
        if order.verb == "gather":
            if order.target in self.bank.fields:
                return self.bank.fields[order.target]
            return next((r for r in self.nodes if r.id == order.target), None)
        return self.own.get(order.target)

    def object_type(self, u):
        if isinstance(u, Node):
            code, cls = u.shape
            row = self.catalog.resources.get(code)
            return (code, 900+row["class_id"]) if row else (code, cls)
        k = self.catalog.ids.get(u.kind, -1)
        return (621 if k == 109 and not u.finished else k), self.catalog.classes.get(k, -1)

    def worker_language(self, f, u, order):
        """DE field 72, derived only from the observer's own worker task."""
        if order.verb in ("build", "finish"):
            return 5122
        if order.verb == "repair":
            return 5127
        if order.verb == "gather":
            node = self.supply.get(order.target)
            if node:
                if node.kind in ("wood", "stone", "gold", "fish"):
                    return {"wood": 5125, "stone": 5126, "gold": 5482, "fish": 5499}[node.kind]
                if node.source in ("hunt", "boar", "deer"):
                    return 5124
                if node.source in ("herd", "sheep"):
                    return 5496
                if node.source == "farm":
                    return 5123
                if node.source == "berry":
                    return 5402
            f.approximate("labor:unknown-source-name")
            return -1
        if order.verb == "drop":
            f.approximate("labor:drop-role-unavailable")
        return 5606

    def _farm_readout(self, f, u, field):
        """Building stock and a carrier's cargo are distinct. Use current own observations only."""
        if (self.own.get(u.id) is not u or u.kind != "farm" or not u.finished
                or self.catalog.ids.get("farm") != 50):
            return None
        node = self.bank.known.get(u.resource_id)
        if not node or node[1] != "food" or node[4] != "land" or node[5] != self.view.tick:
            return None
        f.approximate("farm:own-food-readout")
        # The client reports type 16 on the field. This does not change
        # material IDs on the villager, the gather order or the ledger.
        return 16 if field == 15 else node[3]

    def resource_stat(self, f, u, field):
        if field in (52, 53) and u.destination is not None:
            return rounded(100*u.destination[field-52])
        # An aggregate hunt site does not identify a deer or a boar.
        # Only properties shared by every possible template are known.
        codes = (48, 65) if u.source == "hunt" else (u.shape[0],)
        key = {3: "category", 12: "reach100", 13: "speed100",
               58: "blast_radius100", 59: "blast_level"}.get(field)
        if key is None:
            return None
        rows = [self.catalog.resources.get(k, {}) for k in codes]
        results = {r.get(key) for r in rows}
        if results == {None}:
            return None
        if len(results) != 1:
            f.approximate(f"node:ambiguous-field:{field}")
            return -1
        value = results.pop()
        return rounded(value/100) if field == 12 else value

    def field(self, f, field, u=None, index=-1, *, code=None):
        if u is None and code is None:
            return -1
        if code is None:
            code, cls = self.object_type(u)
        else:
            code = self.catalog.lines.get(code, (code,))[0]
            cls = self.catalog.classes.get(code, -1)
        if field == -1:
            return index
        if field == 0 and u is not None:
            return self.handle(u)
        if field == 1:
            return code
        if field == 2:
            return cls
        if isinstance(u, Node) and field in (22, 29, 70, 74, 75, 76, 77, 78, 79):
            return -2 if field == 29 else 0
        if field == 81:
            return self.catalog.base.get(code, code)
        if field == 82:
            name = self.catalog.objects.get(code)
            return self.catalog.ids.get(self.bank.aliases.get(name, name), -1)
        if u is not None:
            if field in (8, 9):
                return floor(u.pos[field-8])
            if field in (38, 39):
                return rounded(100*u.pos[field-38])
            if field in (37, 40):
                return int(self.grid.elevation(u.pos)) * (100 if field == 40 else 1)
            if field in (44, 45, 46, 80):
                point = self.mem["point"]
                if field == 80:
                    point = tuple(k/100 for k in point)
                distance = dist(u.pos, point)
                if field == 46:
                    return rounded(distance*distance)
                return rounded(distance * (100 if field in (45, 80) else 1))
            if field == 10:
                return int(u.hp)
            if field == 19:
                return status(u)
            if field == 20:
                return self.seat.ids.get(owner(u, self.view.owner), 0)
            if field == 32 and (isinstance(u, Node) or owner(u, self.view.owner) == self.view.owner):
                return self.assignments[u.id]
            if field == 73:
                return self.flags.get(self.handle(u), -2)
            if field in (7, 23):
                target = self.current_target(u)
                if not target:
                    return -1
                return self.object_type(target)[1] if field == 7 else self.handle(target)
        if isinstance(u, Node):
            if self.catalog.resources:
                value = self.resource_stat(f, u, field)
                if value is not None:
                    return value
            if u.live is not None and field in (5, 6):
                return (610 if field == 5 else 710) if u.destination is not None else -1
            if field == 3:
                return 15 if u.kind == "wood" else 10
            if field == 4:
                return 1
            if field == 15:
                return RES.index("food" if u.kind == "fish" else u.kind)
            if field == 16:
                return u.hp
            if field in (5, 6, 17, 18, 28):
                return -1 if field in (5, 6) else 0
            f.approximate(f"node:field:{field}")
            return -1
        name = self.catalog.objects.get(code) if u is None else u.kind
        public = u is not None and owner(u, self.view.owner) != self.view.owner
        spec = (self.bank.public_types if public else self.bank.types).get(name)
        if spec is None:
            f.approximate(f"type-data:unavailable:{code}")
            return -1
        if field == 3:
            return 80 if spec.footprint else 70
        if field == 4:
            if spec.footprint:
                return 10 if spec.attack or spec.producer else 2
            return 3 if spec.gathers else 4
        if field in (74, 75, 76, 77):
            if code not in self.catalog.hero_flags:
                f.approximate("object:hero-flags-unavailable")
            flags = self.catalog.hero_flags.get(code, 0)
            if field == 74:
                return flags
            return int(bool(flags & {75: 1, 76: 5, 77: 3}[field]))
        if field == 78:
            if code not in self.catalog.frame_delays:
                f.approximate("object:frame-count-unavailable")
                return -1
            return self.catalog.frame_delays[code]
        if field == 70:
            if not spec.projectile:
                return 0
            if public:
                f.approximate("contact:unknown-projectile-lead")
                return 0
            if u is None:
                f.approximate("type-data:unknown-projectile-lead")
                return 0
            if "projectiles" not in getattr(self.view, "modules", ()):
                f.approximate("object:no-projectile-model")
            return int(getattr(u, "projectile_lead", False))
        if field in (11, 12, 13, 26, 27, 28, 54, 57, 62, 90):
            if public:
                f.approximate("contact:base-stats")
            return rounded({11: spec.hp, 12: spec.reach, 13: spec.speed*100,
                            26: spec.armor, 27: spec.shield, 28: spec.attack,
                            54: spec.reload*1000, 57: spec.seconds, 62: spec.minimum,
                            90: spec.windup*1000}[field])
        if field in (58, 59):
            # The active rules profile has no dynamic radius or level
            # modifiers. This pair is per form, including zero-radius actors.
            if code in self.catalog.blast:
                return self.catalog.blast[code][field-58]
            if hasattr(self.view, "partners"):
                f.approximate("object:base-blast")
            return 0 if field == 58 else 3
        if field == 56:
            return next((self.catalog.ids[k] for k in producers(spec, self.bank.aliases) if k in self.catalog.ids), -1)
        if u is not None:
            order = getattr(u, "order", None)
            if field in (5, 6):
                if not order and u.id in self.view.building_workers:
                    return 602 if field == 5 else 702
                verb = order.verb if order else ""
                action = _ACT.get(verb, -1)
                if verb == "move" and not public and u.id in self.explorers:
                    action = 605
                if verb == "gather":
                    node = self.supply.get(order.target)
                    if node and (node.source in ("herd", "sheep", "hunt", "deer", "boar")
                                 or node.kind == "wood" and field == 5):
                        action = 613
                return action+100 if field == 6 and action >= 0 else action
            if field in (22, 79):
                if not hasattr(self.view, "activity"):
                    f.approximate("object:activity-unavailable")
                elif public:
                    f.approximate("contact:visible-activity-only")
                moved, attempts, _ = self.activity.get((owner(u, self.view.owner), u.id), (0, 0, 0))
                return moved*1000 // self.view.hz if field == 22 else attempts
            if field == 29:
                relations = getattr(self.view, "relations", None)
                if relations and not public:
                    for actor, locked, _ in relations.gates:
                        if actor == u.id:
                            return int(locked)
                if cls == 939 or u.kind in ("gate", "palisade_gate"):
                    f.approximate("object:gate-lock-unknown")
                    return -1
                return -2
            if field == 36 and not spec.footprint:
                return 0
            if field in (32, 33, 34, 36):
                f.approximate("contact:tasks-or-attacker-unknown")
                if field == 33:
                    return sum(o.order.verb == "attack" and o.order.target == u.id
                               for o in self.view.own) if public else 0
                if field == 36:
                    if public:
                        return -1
                    tick = self.mem.get("last_threat_ticks", {}).get(u.id)
                    return max(0, 60 - (self.view.tick-tick)//self.view.hz) if tick is not None else 0
                return -1
            if field == 61:
                if public or not u.finished or (u.queue and not hasattr(self.view, "activity")):
                    f.approximate("object:progress-unavailable")
                    return -1
                if not u.queue:
                    return 0 if spec.footprint else -2
                return self.activity.get((self.view.owner, u.id), (0, 0, 0))[2]
            if field == 60:
                if public:
                    f.approximate("contact:unknown-activity")
                    return -1
                if not u.queue:
                    return 0
                return 103 if u.queue[0] in self.bank.techs else 102
            if field == 30:
                if public:
                    f.approximate("contact:unknown-carrier")
                    return -2
                if not u.inside:
                    return -2
                f.approximate("object:own-carrier-handle")
                carrier = self.own.get(u.inside)
                return self.handle(carrier) if carrier else -2
            if field in (17, 18, 31, 41, 49):
                if public:
                    f.approximate("contact:unknown-activity")
                    return -1
                if field == 17:
                    return int(bool(u.inside))
                if field == 18:
                    return u.capacity_used
                if field == 31:
                    return len(u.queue)
                if field == 41:
                    return int(bool(u.queue and u.queue[0] in self.bank.techs))
                return int(order.verb in ("idle", "guard") and not u.queue)
            if self.script_farm_visibility and not public and field in (15, 16):
                value = self._farm_readout(f, u, field)
                if value is not None:
                    return value
            if field == 16:
                return getattr(u, "cargo", -1)
            if field == 15:
                if not public and u.resource_id in self.supply:
                    site = self.supply[u.resource_id]
                    return RES.index("food" if site.kind == "fish" else site.kind)
                return -1
            if field in (14, 71):
                if public or order.verb != "gather":
                    return -1
                node = self.supply.get(order.target)
                if node is None:
                    return -1
                resource = RES.index("food" if node.kind == "fish" else node.kind)
                if field == 14:
                    if u.kind == "fishing_ship":
                        return self.catalog.ids["dock"]
                    return self.catalog.ids[("mill", "lumber_camp", "mining_camp", "mining_camp")[resource]]
                return resource
            if field == 63:
                if public:
                    f.approximate("contact:unknown-target-time")
                    return -2
                since = self.mem["attack_since"].get((u.id, order.target))
                if since is None:
                    return -2
                f.approximate("object:sampled-target-time")
                return f.ms-since
            if 64 <= field <= 69:
                # These fields are booleans. Do not substitute an out-of-domain
                # sentinel into scripts performing arithmetic on the indicator.
                tech = ("heresy", "faith", "redemption", "atonement", "theocracy", "spies")[field-64]
                if public:
                    f.approximate("contact:unknown-tech:"+tech)
                    return 0
                if tech not in self.bank.techs:
                    f.approximate("object:unmodeled-tech:"+tech)
                    return 0
                f.approximate("object:tech-beneficiary:"+tech)
                return int(tech in self.view.techs)
            if field == 72:
                if not public and order is not None and (u.kind == "villager" or code == 83):
                    return self.worker_language(f, u, order)
                f.approximate("object:unknown-language-id")
                return -1
            if field in (21, 24, 25):
                if self.posture and field != 24:
                    if public:
                        f.approximate("contact:unknown-posture")
                        return 0
                    if field == 21:
                        pending = self.stance_updates.get(u.id)
                        return pending.target if pending else getattr(u, "stance", 0)
                    current = self.bank.sent.get(u.id) or order
                    return int(current is not None and current.verb == "patrol")
                pose = self.poses.get(self.handle(u), (-1, 0, 0))
                return pose[{21: 1, 24: 0, 25: 2}[field]]
            if field == 55:
                if public:
                    # The visible contact has no private weapon timer. Treat
                    # it as ready rather than consulting the referee.
                    f.approximate("contact:assume-ready")
                    return 0
                return max(0, (u.ready-self.view.tick)*1000 // self.view.hz)
            if field == 35:
                if spec.gathers:
                    return 0
                f.approximate("contact:under-attack-window")
                tick = None if public else self.mem.get("last_threat_ticks", {}).get(u.id)
                return int(tick is not None and self.view.tick-tick < 30*self.view.hz)
            if field in (50, 51, 52, 53):
                f.approximate("movement:destination")
                point = order.point if order and order.point else u.pos
                return rounded(point[(field-50)%2] * (100 if field >= 52 else 1))
            if field in (47, 48):
                f.approximate("point:medium-only")
                return int(spec.medium == "land") if field == 48 else 1 + int(spec.medium == "water")
        raise ScriptError(f"unsupported object data field {field} for {code}")

    def execute(self, f, op, a):
        if op.startswith("up-set-target"):
            if op == "up-set-target-object":
                ids = self.entries[self.side(f, a[0])]
                i = f.value(*a[1:])
                handle = ids[i] if 0 <= i < len(ids) else None
            else:
                handle = f.value(*a)
            if handle not in self.objects:
                return False
            self.mem["selected"] = handle
            return True
        code, obj = None, self.selected
        if "type-data" in op:
            code, obj = f.value(*a[:2]), None
            a = a[2:]
        if "target-data" in op:
            obj = self.current_target(obj)
        exists = obj is not None or code is not None
        v = self.field(f, f.num(a[0]), obj, code=code)
        if op.startswith("up-get-"):
            f.put(f.key(a[1]), v)
            return exists
        return exists and f.test(v, *a[1:])
