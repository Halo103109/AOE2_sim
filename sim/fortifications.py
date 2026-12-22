"""Authorize replacement of paid, completed wall segments by an owned gate."""
from __future__ import annotations


class Fortifications:
    def __init__(self, settings):
        names = settings.get("segments")
        if (set(settings) != {"segments"} or not isinstance(names, list) or not names
                or not all(type(k) is str and k.strip() for k in names)
                or len(set(names)) != len(names)):
            raise ValueError("fortifications needs distinct segment type names")
        self.segments = frozenset(names)
        # Only accepted build orders confer a right to replace. Map setup,
        # spawned objects and unrelated structures never enter this set.
        self.paid = set()

    def bind(self, w):
        rel = w.systems.relations
        if not rel or not rel.gates or rel.gates & self.segments:
            raise ValueError("fortifications requires separate gates in relations")
        for key in self.segments | rel.gates:
            spec = w.rules.types.get(key)
            if (not spec or spec.medium != "land" or not spec.footprint or spec.housing
                    or spec.garrison or spec.transport or key in w.rules.supplies):
                raise ValueError("expected a stationary land wall or gate")
            if key in self.segments and spec.dimensions != (1, 1):
                raise ValueError("each wall segment must occupy a single cell")
            if key in rel.gates and sorted(spec.dimensions) != [1, 4]:
                raise ValueError("gate must span four adjacent wall cells")

    def replacement(self, w, owner, item, cells):
        if item.name not in w.systems.relations.gates or len(cells) != 4:
            return ()
        ids = {w.grid.solid.get(tile) for tile in cells}
        if len(ids) != 4 or not ids <= self.paid:
            return ()
        segments = []
        for uid in sorted(ids):
            u = w.units.get(uid)
            if (not u or u.owner != owner or u.kind not in self.segments or u.builders_needed
                    or u.capacity_used or u.queue or u.hp <= 0 or w.spec(u).housing):
                return ()
            segments.append(u)
        return tuple(segments)

    def record(self, host):
        if host.kind in self.segments:
            self.paid.add(host.id)

    def replace(self, w, segments):
        # Called only after all validation and charging. This is neither a
        # cancellation refund nor an enemy kill, and leaves no extra vacancy.
        for u in segments:
            w.grid.remove(u.pos, w.spec(u))
            del w.units[u.id]
            type(w).on_removed(w, u)
            w.event("replaced_wall", u.id, owner=u.owner, kind_name=u.kind)
        w._dirty = True

    def state(self):
        return {"paid": sorted(self.paid)}
