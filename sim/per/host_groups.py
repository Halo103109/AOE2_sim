"""Bounded simulation of native attack groups using one seat's observations.

Only priority settings and reset operations are deterministic script data.
Grouping, persistence, candidate weights and movement require a diagnostic
scan. Never recruit a worker, take over an explicit order or consult a world.
"""
from math import ceil, dist

from ..combat import can_target
from ..model import Order
from ..posture import eligible, PASSIVE, STAND
from .language import ScriptError


# Keep legacy bridges that store unbound token names unchanged unless enabled.
GROUP_CONSTANTS = {
    "sn-minimum-attack-group-size": 16, "sn-maximum-attack-group-size": 26,
    "sn-number-attack-groups": 36, "sn-number-boat-attack-groups": 58,
    "sn-minimum-boat-attack-group-size": 59, "sn-maximum-boat-attack-group-size": 60,
    "sn-percent-attack-soldiers": 227, "sn-percent-attack-boats": 228,
    "sn-enable-offensive-priority": 254, "sn-wall-targeting-mode": 262,
    "sn-disable-attack-groups": 271, "priority-offense": 0, "priority-defense": 1,
}
_DEFAULTS = {16: 4, 26: 10, 36: 0, 58: 0, 59: 1, 60: 5, 74: 20,
             227: 75, 228: 75, 254: 0, 262: 0, 271: 0}
_DOMAINS = (("land", 36, 16, 26, 227), ("water", 58, 59, 60, 228))
_SET = {"up-set-offense-priority": 0, "up-set-defense-priority": 1}


# AIRef, up-set-defense-priority and up-set-offense-priority. The
# distinction between an object ID and a class matters for upgraded units.
_DEFENSE_BY_TYPE = {
    598: 5, 50: 10, 199: 10, 103: 20, 209: 20, 562: 30, 68: 40, 584: 50,
    84: 100, 70: 250, 12: 500, 87: 500, 101: 500, 104: 500, 49: 500, 45: 500,
    109: 1000, 621: 1000, 79: 2000, 234: 3000, 235: 4000, 236: 5000,
    82: 10000, 276: 20000,
}
_OFFENSE_BY_TYPE = {6: 4, 7: 4, 35: 5, 422: 5, 548: 5}
_OFFENSE_BY_CLASS = {
    903: 0, 927: 0, 939: 0, 949: 0, 951: 0, 952: 0, 954: 0,
    906: 1, 912: 1, 924: 1, 935: 1, 945: 1, 947: 1, 950: 1, 956: 1, 957: 1,
    928: 2, 946: 2, 900: 3, 923: 3, 926: 3, 936: 3, 944: 3,
    913: 6, 955: 6, 904: 7, 919: 7, 958: 7, 959: 7, 917: 8, 918: 8, 943: 8,
    922: 9, 953: 9, 920: 10, 902: 11, 921: 11,
}


class Groups:
    actions = {**dict.fromkeys(_SET, 4), "up-reset-target-priorities": 2,
               "attack-now": 0, "up-reset-attack-now": 0}
    facts = {}

    def prepare_groups(self, f):
        self.group_orders = {}
        self.group_approaches = {}
        if self.script_groups:
            for key, default in _DEFAULTS.items():
                f.sn.setdefault(key, default)
            self.mobilize = False

    def target_priority(self, contact, defense):
        """Resolve a visible type, its base rank and class in this seat's bank."""
        side = int(defense)
        settings = self.mem.get("priorities", {}).get(side, {})
        code = self.catalog.ids.get(contact.kind)
        group = self.catalog.classes.get(code)
        base = self.catalog.base.get(code, code)
        cleared = self.mem.get("cleared", {}).get(side)
        if not self.bank.book.get("script_priority_defaults", False):
            return settings.get(base, settings.get(group, -1 if defense and cleared else 0))

        if defense and code == 109 and not contact.finished:
            code = 621
        # Positive base types apply to upgraded ranks. A negative line token
        # is ignored at write time. Reset-to-default and clear are distinct.
        for key in (code, base, group):
            if key in settings:
                return settings[key]
        if cleared:
            return -1 if defense else 0
        if defense:
            return _DEFENSE_BY_TYPE.get(code, 500 if group == 939 else -1)
        return _OFFENSE_BY_TYPE.get(code, _OFFENSE_BY_CLASS.get(group, -1))

    def execute(self, f, op, a):
        if not self.script_groups:
            if op not in _SET:
                raise ScriptError("requires script_groups")
            f.approximate("manager:"+op)
            key = tuple(f.resolve(t) for t in a[:-1])
            self.mem.setdefault("settings", {})[op, key] = f.value(*a[-2:])
            return True
        if op in _SET:
            side, code, value = _SET[op], f.value(*a[:2]), f.value(*a[2:])
            if not -1 <= value <= (32767 if side else 11):
                f.approximate("groups:priority-out-of-range")
                value = min(32767 if side else 11, max(-1, value))
            # Negative object line tokens do not set a priority. A positive
            # base type applies to the whole line, overriding its class.
            if code >= 0:
                self.mem.setdefault("priorities", {}).setdefault(side, {})[code] = value
        elif op == "up-reset-target-priorities":
            side, mode = map(f.num, a)
            if side not in (0, 1) or mode not in (0, 1):
                raise ScriptError("invalid targeting priority bank or reset mode")
            self.mem.setdefault("priorities", {})[side] = {}
            self.mem.setdefault("cleared", {})[side] = bool(mode)
        else:
            self.mobilize = op == "attack-now"
            if not self.mobilize:
                self.mem.pop("mobilized", None)
        return True


def _candidates(service, f, defense):
    view, catalog = service.view, service.catalog
    target = 0 if defense else f.sn.get(249, 0)
    if target < 0:
        f.approximate("groups:ally-assistance")
        return []
    owner = service.seat.players.get(target)
    home = service.mem.get("last_town_center", service.seat.home)
    rows = []
    for visible, contacts in ((True, view.visible), (False, view.memory)):
        for contact in contacts:
            if (contact.owner in view.allies or contact.owner not in service.scan.active
                    or (target and contact.owner != owner)):
                continue
            spec = service.bank.public_types[contact.kind]
            if not visible and not spec.footprint:
                continue
            if defense and (not visible or not spec.footprint or dist(home, contact.pos) > f.sn[74]):
                continue
            cls = catalog.classes.get(catalog.ids.get(contact.kind))
            if cls in (927, 939) and not f.sn[262]:
                continue
            score = service.target_priority(contact, defense) if defense or f.sn[254] == 1 else 0
            if defense and score < 0:
                continue
            rows.append((contact, spec, visible, score))
    return rows


def _select(service, actor, rows, previous):
    spec = service.bank.types[actor.kind]
    handle = previous.target if previous and previous.verb == "attack" else None
    code = service.catalog.ids.get(actor.kind)
    stationary = service.catalog.is_ram(code) or service.catalog.base.get(code, code) == 420
    best = None
    for contact, enemy, visible, score in rows:
        if not can_target(spec, enemy):
            continue
        # Retain a valid non-negative target. A target at -1 yields as
        # soon as a better alternative enters sight. Never use referee IDs.
        locked = visible and contact.id == handle and score >= 0
        rank = (not locked, not visible, -score, bool(enemy.speed) == stationary,
                dist(actor.pos, contact.pos), contact.id)
        if best is None or rank < best[0]:
            best = rank, contact, visible
    if best is None:
        return None
    _, contact, visible = best
    if visible:
        return Order(actor.id, "attack", contact.id)
    grid = service.bank.gov.grid
    key = (contact.pos, spec.medium)
    if key not in service.group_approaches:
        service.group_approaches[key] = grid.around(contact.pos, 8, spec.medium,
                                                   facing=service.seat.facing)
    points = service.group_approaches[key]
    if points:
        return Order(actor.id, "assault", point=points[0])
    return None


def _available(service):
    earlier = service.mem.get("group_tasks", {})
    mobile = {"land": [], "water": []}
    prior = {}
    for u in service.view.own:
        spec = service.bank.types[u.kind]
        if (not u.finished or u.inside or not eligible(spec) or spec.medium not in mobile
                or u.id in service.bank.sent or u.id in service.explorers
                or u.id in service.stance_updates or getattr(u, "stance", 0) in (STAND, PASSIVE)):
            continue
        if u.id in earlier and earlier[u.id][1] == u.order:
            prior[u.id] = earlier[u.id]
        elif u.order.verb != "idle":
            continue
        mobile[spec.medium].append(u)
    return mobile, prior


def _group_size(f, remaining, count, minimum, maximum):
    if remaining <= 0 or count < 1:
        return 0
    if maximum < minimum or minimum < 0 or maximum < 0:
        f.approximate("groups:inconsistent-sizes")
    minimum = max(1, minimum)
    if maximum < minimum or remaining < minimum:
        return 0
    # Fill up to the requested number, leaving incomplete groups unassigned.
    groups = min(count, remaining // minimum)
    return min(remaining, maximum * groups)


def assign(service, f):
    """Plan after explicit commands, before any automatic ranged response."""
    if not service.script_groups:
        return
    mem = service.mem
    if (not service.mobilize and not mem.get("mobilized") and not mem.get("group_tasks")
            and not f.sn[36] and not f.sn[58] and 1 not in mem.get("priorities", {})):
        return
    pools, prior = _available(service)
    active = {u.id for rows in pools.values() for u in rows}
    now = mem.get("mobilized", set()) & active
    desired = {}
    for medium, group, minimum, maximum, pct in _DOMAINS:
        pool = sorted(pools[medium], key=lambda u: (u.id not in prior, u.id))
        if not pool:
            continue
        if service.mobilize:
            f.approximate("groups:attack-now")
            reserve = [u.id for u in pool if u.id not in now and u.id not in prior]
            amount = ceil(len(reserve) * min(100, max(0, f.sn[pct])) / 100)
            now.update(reserve[:amount])
        desired.update((u.id, "now") for u in pool if u.id in now)
        rest = [u for u in pool if u.id not in now]
        n = _group_size(f, len(rest), f.sn[group], f.sn[minimum], f.sn[maximum])
        if n and not f.sn[271]:
            desired.update((u.id, "group") for u in rest[:n])
        if 1 in mem.get("priorities", {}) or n and f.sn[271]:
            defenders = rest[:n] if n and f.sn[271] else rest[n:]
            desired.update((u.id, "town") for u in defenders)
    if now:
        mem["mobilized"] = now
    else:
        mem.pop("mobilized", None)
    choices = {}
    tasks = {}
    for uid, role in desired.items():
        defense = role == "town"
        if defense not in choices:
            choices[defense] = _candidates(service, f, defense)
        rows = choices[defense]
        if not rows:
            continue
        f.approximate("groups:"+role)
        u = service.own[uid]
        old_role, old = prior.get(uid, (None, None))
        order = _select(service, u, rows, old if old_role == role else None)
        if order is not None and service.bank.send(u, order.verb, order.target, point=order.point):
            tasks[uid] = (role, order)
            if order != u.order:
                service.group_orders[uid] = role
    if tasks:
        mem["group_tasks"] = tasks
    else:
        mem.pop("group_tasks", None)
