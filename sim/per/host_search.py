"""Direct targeting lists, cursors, filters and control groups for one seat."""
from __future__ import annotations

from math import dist

from .host_objects import Node, status
from .language import ScriptError
from .register_ops import _TESTS

_FIND = {name: 4 for name in ("up-find-local", "up-find-remote", "up-find-resource",
                              "up-find-status-local", "up-find-status-remote")}
_BOTH = {**_FIND, "up-add-object-by-id": 3}
_CAP = 240
_POOL_LIMIT = 256  # Bound the number of distinct queries held for one seat observation.


def within(value, limits):
    lo, hi = limits
    return (lo == -1 or value >= lo) and (hi == -1 or value <= hi)


class Search:
    facts = {**_BOTH, "up-can-search": 1, "up-group-size": 4}
    actions = {
        **_BOTH, "up-reset-search": 4, "up-full-reset-search": 0, "up-reset-filters": 0,
        "up-get-search-state": 1, "up-clean-search": 3, "up-remove-objects": 4,
        "up-create-group": 4, "up-modify-group-flag": 3, "up-reset-group": 2,
        "up-set-group": 3, "up-get-group-size": 3,
        "up-filter-include": 4, "up-filter-exclude": 4, "up-filter-distance": 4,
        "up-filter-range": 4, "up-filter-garrison": 4, "up-filter-status": 4,
        "fe-filter-garrisoned": 2,
    }

    def prepare_search(self, f):
        # Only candidate order is stable for the lifetime of this View.
        # Cursors, flags, distance filters and result lists remain live.
        self._unit_pools = {}
        self._node_pools = {}
        self.entries = self.mem.setdefault("lists", {1: [], 2: []})
        self.last = self.mem.setdefault("last", {1: 0, 2: 0})
        self.cursors = self.mem.setdefault("cursors", {})
        self.filters = self.mem.setdefault("filters", {})
        for group in (self.entries, self.groups):
            for handles in group.values():
                handles[:] = [i for i in handles if i in self.objects]

    def side(self, f, raw):
        n = f.num(raw)
        if n not in (1, 2):
            raise ScriptError(f"invalid search source {n}")
        return n

    def reset_search(self, f, a):
        local_index, local_list, remote_index, remote_list = map(f.num, a)
        for side, clear, empty in ((1, local_index, local_list), (2, remote_index, remote_list)):
            if clear:
                self.cursors.pop(side, None)
            if empty:
                self.entries[side].clear()
                self.last[side] = 0

    def filter_setup(self, f, op, a):
        if op == "fe-filter-garrisoned":
            mode = f.value(*a)
            if mode not in (0, 1, 2):
                raise ScriptError(f"invalid garrison filter {mode}")
            self.filters["inside"] = mode
        elif op == "up-filter-range":
            self.filters["garrison"] = tuple(map(f.num, a[:2]))
            self.filters["distance"] = tuple(map(f.num, a[2:]))
        elif op in ("up-filter-include", "up-filter-exclude"):
            self.filters[op[10:]] = tuple(map(f.num, a))
        else:
            self.filters[op[10:]] = (f.value(*a[:2]), f.value(*a[2:]))

    def eligible(self, f, u, use_status, remote_id=False, *, spent_site=False):
        filters = self.filters
        if use_status:
            expected, which = filters.get("status", (2, 0))
            if expected != -1 and (5 if spent_site else status(u)) != expected:
                return False
            # ObjectList is not an upper bound on status. Active and inactive
            # objects may have exactly the same status.
            if which not in (-1, 0, 1):
                raise ScriptError(f"unknown object list {which}")
            inactive = isinstance(u, Node) and u.kind == "fish"
            if which != -1 and bool(which) != inactive:
                return False
        elif not remote_id and status(u) != 2:
            return False
        inside = bool(getattr(u, "inside", False))
        mode = filters.get("inside", 0)
        # DE: 0 excludes passengers, 1 includes both, 2 only passengers.
        if mode == 0 and inside or mode == 2 and not inside:
            return False
        if "garrison" in filters and not within(getattr(u, "capacity_used", 0), filters["garrison"]):
            return False
        if "distance" in filters:
            center, limits = self.mem["point"], filters["distance"]
            accepts = within(dist(u.pos, center), limits)
            if self.mem.get("unchecked_point") and limits != (-1, -1):
                # Direct searches often receive plain map coordinates through
                # the unchecked setter. Do not guess when choosing a different
                # scale would change the decision for this candidate.
                precise = (center[0] / 100, center[1] / 100)
                if within(dist(u.pos, precise), limits) != accepts:
                    f.approximate("point:unchecked-search-center")
                else:
                    f.state.counters["point/equal-distance-filter"] += 1
            if not accepts:
                return False
        for key, fields in (("include", (4, 5, 6, 48)), ("exclude", (4, 5, 6, 2))):
            for field, k in zip(fields, filters.get(key, ())):
                if k != -1 and (self.field(f, field, u) == k) != (key == "include"):
                    return False
        return True

    def find_spent_farms(self, f, focus, op, code):
        # Model one explicit status search only. Keep the actual farm handle,
        # the ordinary catalog and all object fields intact. Rice is unverified.
        if (self.spent_search and op == "up-find-status-remote" and code == 357
                and focus == self.view.owner and self.filters.get("status") == (5, 0)
                and self.catalog.ids.get("farm") == 50 and code not in self.catalog.objects
                and self.spent_sites):
            f.approximate("farm:spent-search-357-v1")
            return self.spent_sites
        return ()

    def find(self, f, op, a):
        code, limit = f.value(*a[:2]), max(0, f.value(*a[2:]))
        side = 1 if op.endswith("local") else 2
        resources = op == "up-find-resource"
        focus = self.view.owner if side == 1 else self.focus(f)
        spent = self.find_spent_farms(f, focus, op, code) if code == 357 else ()
        if spent:
            candidates = spent
        elif resources or (side == 2 and f.sn.get(251) == 0):
            focus = 0
            candidates = self._node_pools.get((code, resources))
            if candidates is None:
                candidates = tuple(u for u in self.nodes if (
                    u.resource(code) and u.owner in (0, self.view.owner) if resources else
                    u.owner == 0 and (code == -1 or code in self.object_type(u))))
                if f._fast and len(self._node_pools) < _POOL_LIMIT:
                    self._node_pools[code, resources] = candidates
        else:
            candidates = self.search_objects(f, code, focus)
        key = (focus, code, resources)
        previous, offset, _ = self.cursors.get(side, (None, 0, True))
        if previous != key:
            offset = 0
        entries = self.entries[side]
        start = len(entries)
        while offset < len(candidates) and len(entries)-start < limit and len(entries) < _CAP:
            obj = candidates[offset]
            offset += 1
            if self.hidden_farms and code == 50 and op == "up-find-local" and obj.id in self.hidden_farms:
                # The physical building is still selectable and renewable.
                f.approximate("farm:spent-local-search")
                continue
            direct_id = op == "up-find-remote" and code == self.object_type(obj)[0] and code > 0
            if spent:
                eligible = self.unreserved_farm(obj) and self.eligible(f, obj, True, spent_site=True)
            else:
                eligible = self.eligible(f, obj, "status" in op or resources, direct_id)
            if eligible:
                entries.append(self.handle(obj))
        self.last[side] = len(entries)-start
        self.cursors[side] = key, offset, offset < len(candidates)
        return self.last[side] > 0

    def update_list(self, f, op, a):
        side = self.side(f, a[0])
        ids = self.entries[side]
        if op == "up-add-object-by-id":
            handle = f.value(*a[1:])
            obj = self.objects.get(handle)
            if obj is None or len(ids) >= _CAP:
                return False
            ids.append(handle)
            return True
        field = f.num(a[1])
        if op == "up-remove-objects":
            # A filter reads the same scalar right operand for every object.
            # Only hoist validated literal/register reads with no diagnostics.
            spec, raw = a[2:]
            mode, _, sign = spec.partition(":")
            test = _TESTS.get(sign)
            rhs = f._literals.get(raw) if f._fast else None
            if mode == "g" and rhs is not None and 1 <= rhs <= 16000:
                rhs = f.goals.get(rhs, -1)
            elif mode != "c":
                rhs = None
            if rhs is None or test is None:
                ids[:] = [h for i, h in enumerate(ids) if not f.test(
                    self.field(f, field, self.objects[h], i), spec, raw)]
            elif field == -1:
                ids[:] = [h for i, h in enumerate(ids) if not test(i, rhs)]
            elif field == 73:
                ids[:] = [h for h in ids if not test(self.flags.get(h, -2), rhs)]
            else:
                ids[:] = [h for i, h in enumerate(ids) if not test(
                    self.field(f, field, self.objects[h], i), rhs)]
        else:
            how = f.num(a[2])
            if field == -1:
                ids[:] = dict.fromkeys(ids)
            if how in (1, 2):
                ids.sort(key=lambda h: h if field == -1 else self.field(f, field, self.objects[h]),
                         reverse=how == 2)
            elif how:
                raise ScriptError(f"unimplemented search ordering {how}")
        return True

    def control_group(self, f, op, a):
        gid = f.value(*((a[:2]) if op in ("up-group-size", "up-get-group-size") else a[-2:]))
        if not 0 <= gid <= 19:
            if op in ("up-group-size", "up-get-group-size"):
                f.approximate(f"group:out-of-range:{gid}")
                if op == "up-group-size":
                    return f.test(0, *a[2:])
                f.put(f.key(a[2]), 0)
                return True
            raise ScriptError(f"invalid group {gid}")
        handles = self.groups.setdefault(gid, [])
        if op == "up-create-group":
            start, n = map(f.num, a[:2])
            start = max(0, f.get(start)) if start else 0
            n = min(40, max(0, f.get(n))) if n else 40
            handles[:] = self.entries[1][start:start+n]
        elif op == "up-reset-group":
            handles.clear()
        elif op == "up-set-group":
            self.entries[self.side(f, a[0])][:] = handles
        elif op == "up-modify-group-flag":
            enabled = f.num(a[0])
            for h in handles:
                if enabled:
                    self.flags[h] = gid
                else:
                    self.flags.pop(h, None)
        elif op == "up-group-size":
            return f.test(len(handles), *a[2:])
        elif op == "up-get-group-size":
            f.put(f.key(a[2]), len(handles))
        return True

    def execute(self, f, op, a):
        if op in _FIND:
            return self.find(f, op, a)
        if op == "up-full-reset-search":
            self.reset_search(f, ("1",)*4)
            self.filters.clear()
        elif op == "up-reset-search":
            self.reset_search(f, a)
        elif op == "up-reset-filters":
            self.filters.clear()
        elif op == "up-get-search-state":
            base = f.key(a[0])
            for side in (1, 2):
                f.put(base+2*side-2, len(self.entries[side]))
                f.put(base+2*side-1, self.last[side])
        elif op == "up-can-search":
            side = self.side(f, a[0])
            return len(self.entries[side]) < _CAP and self.cursors.get(side, (None, 0, True))[2]
        elif op in ("up-add-object-by-id", "up-remove-objects", "up-clean-search"):
            return self.update_list(f, op, a)
        elif "group" in op:
            return self.control_group(f, op, a)
        else:
            self.filter_setup(f, op, a)
        return True
