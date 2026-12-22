"""Optional production hold and return-to-work orders for stationary buildings."""
from __future__ import annotations

from .model import Order
from .rules import producers


VERBS = frozenset(("hold_inside", "return_work"))


class Shelter:
    def __init__(self, settings):
        if set(settings) - {"training_capacity"}:
            raise ValueError("unknown shelter setting")
        extra = settings.get("training_capacity", {})
        if not isinstance(extra, dict) or not all(
                type(name) is str and name and type(n) is int and n > 0 for name, n in extra.items()):
            raise ValueError("training_capacity needs building names and positive integer limits")
        self.slots = dict(extra)
        self.modes = {}
        self.recruits = set()
        self.returning = {}    # passenger -> host, pending release (space may be blocked)
        self.tasks = {}        # worker -> (host, previous resource id)

    def bind(self, w):
        for kind in self.slots:
            spec = w.rules.types.get(kind)
            if not spec or not spec.footprint or spec.transport or spec.garrison:
                raise ValueError("extra training slots require a building without ordinary garrison")

    def capacity(self, spec):
        return spec.garrison or self.slots.get(spec.name, 0)

    def admits(self, w, host, player, item):
        spec = w.spec(host)
        return (host.owner == player.slot.id and not host.builders_needed and spec.footprint
                and host.kind in producers(item, player.aliases) and not item.footprint
                and self.modes.get(host.id) == 1 and host.capacity_used < self.capacity(spec))

    def command(self, w, host, order):
        spec = w.spec(host)
        if not spec.footprint or spec.transport or host.builders_needed or not self.capacity(spec):
            return "no_building_capacity"
        if (order.point is not None or order.item or type(order.target) is not int
                or order.target not in (-1, 0, 1) or order.verb == "return_work" and order.target):
            return "invalid_shelter_order"
        mode = order.target
        if order.verb == "hold_inside":
            if mode:
                self.modes[host.id] = mode
            else:
                self.modes.pop(host.id, None)
        # Snapshot the selected passengers. A later board order is a new intent.
        for person in w.units.values():
            if person.inside != host.id:
                continue
            if not mode or mode == -1 and person.id in self.recruits:
                self.returning[person.id] = host.id
            else:
                self.returning.pop(person.id, None)
        return ""

    def remember(self, w, person, host):
        if not w.spec(host).footprint:
            self.tasks.pop(person.id, None)
        elif person.order.verb == "gather":
            self.tasks[person.id] = (host.id, person.order.target)
        elif person.order.verb != "board" or person.order.target != host.id:
            self.tasks.pop(person.id, None)

    def left(self, w, host, person):
        from .economy import command

        resume = self.returning.pop(person.id, None) == host.id
        prior = self.tasks.pop(person.id, None)
        recruit = person.id in self.recruits
        self.recruits.discard(person.id)
        if host.id not in w.units:
            return
        if recruit:
            if w.systems.construction:
                w.systems.construction.trained(w, host, person)
        elif resume and prior and prior[0] == host.id:
            site = prior[1]
            # Only resume a previously known assignment. Never find a new
            # resource here or override a rival farm claim.
            known = w.players[person.owner].resources.get(site)
            if known and known[3] and site in w.nodes:
                why = command(w, person, Order(person.id, "gather", site))
                w.event("resume_blocked" if why else "resumed", person.id, carrier=host.id, reason=why)

    def remove(self, w, unit):
        self.modes.pop(unit.id, None)
        self.recruits.discard(unit.id)
        self.tasks.pop(unit.id, None)
        self.returning.pop(unit.id, None)
        if unit.inside in w.units:
            w.units[unit.inside].capacity_used -= 1
        if w.spec(unit).footprint:
            for key, (carrier, _) in list(self.tasks.items()):
                if carrier == unit.id:
                    del self.tasks[key]

    def settle(self, w):
        from .economy import _unload

        for uid, (host, _) in list(self.tasks.items()):
            person = w.units.get(uid)
            if not person or (person.inside != host and (person.order.verb != "board"
                                                          or person.order.target != host)):
                self.tasks.pop(uid, None)
        for uid, carrier in sorted(self.returning.items()):
            person, host = w.units.get(uid), w.units.get(carrier)
            if not host or not person or person.inside != carrier:
                self.returning.pop(uid, None)
            else:
                # _unload enforces legal cells, occupied exits and water berths.
                # A blocked exit stays pending until space is available.
                _unload(w, host, None, passenger_id=uid)

    def audit(self, w):
        for uid in self.recruits:
            unit = w.units.get(uid)
            if not unit or unit.inside not in w.units:
                raise AssertionError("orphaned sheltered recruit")
            host = w.units[unit.inside]
            if (host.owner != unit.owner or not 0 < host.capacity_used <= self.capacity(w.spec(host))):
                raise AssertionError("invalid sheltered count or ownership")

    def state(self):
        return {"modes": [list(p) for p in sorted(self.modes.items())], "recruits": sorted(self.recruits),
                "returning": [list(p) for p in sorted(self.returning.items())],
                "tasks": [[person, *task] for person, task in sorted(self.tasks.items())]}
