"""Optional Rust command execution behind ``World.issue`` (``aoes_command_*``, version 1).

Off by default and separate from ``use_native``: callers opt in with
``with use_commands(path) as api:``. Rust schedules the batch, decides legality,
reserves stock and population and names one state transition per order. This adapter
asks the rule modules for facts, packs them, and applies the answers through the same
economy helpers as the Python path. Verbs that belong to an attached module, and input
that does not fit the arrays, run through ``World._install``. ``api.report()`` lists
every such order with its cause. An error from Rust raises; it never falls back.

Layouts, coverage and limits: ``sim/native/command.md``.
"""
from __future__ import annotations

from array import array
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
import ctypes
from math import floor, hypot, isfinite

from .. import combat, contention, economy
from ..map import CARDINAL
from ..model import Order, Row, Tribute
from ..rules import producers
from . import ABI_VERSION, _DOUBLE_P, _double_ptr, _validate_path

__all__ = ("COMMAND_VERSION", "CommandAPI", "PartialBatch", "current", "use_commands")

COMMAND_VERSION = 1
LIMIT = 1 << 53     # the bound of the Rust side; also where doubles stop holding every integer

# Positions are the codes of command.rs. test_native_command compares the lists.
VERBS = ("", "idle", "move", "assault", "guard", "attack", "train", "research", "cancel", "gather",
         "drop", "build", "renew", "finish", "board", "unload", "retire", "stance", "hold_inside",
         "rally")
REASONS = ("", "conflict", "unavailable", "unknown", "invalid_retire", "use_cancel_build",
           "invalid_destination", "no_visible_enemy", "incompatible_target", "queue_unavailable",
           "unknown_or_outdated_tech", "unknown_or_outdated_unit", "duplicate_tech", "locked",
           "population", "resources", "empty", "unseen_site", "bad_alignment", "occupied", "no_shore",
           "not_spent_site", "field_busy", "invalid_drop", "empty_load", "no_depot",
           "unknown_resource", "spent_site", "cannot_board", "not_building")
ACTIONS = ("none", "keep", "assign", "aim", "enqueue", "dequeue", "gather", "gather_reset", "return",
           "assign_return", "foundation", "renew", "board", "retire")
_CODES = {verb: code for code, verb in enumerate(VERBS) if verb}

(ITEM, OWNED, PRODUCES, UNLOCKED, CAN_BUILD, HOSTILE, TARGETABLE, GATHERABLE, FARM, STOCKED,
 DEPOT, IN_SIGHT, ALIGNED, TERRAIN, SHORE, SPENT) = (1 << i for i in range(16))
(MOBILE, FOOTPRINT, ARMED, GATHERS, TRANSPORT, WATER, CARGO, RETURNING, SUPPLY) = (
    1 << i for i in range(9))

_I64 = ctypes.POINTER(ctypes.c_int64)
_Z = ctypes.c_size_t
_EMPTY = ctypes.pointer(ctypes.c_int64(0))
_ZERO = array("q", (0,))
_ROWS = (_I64, _Z)
_SIGNATURES = {
    "schedule": (*_ROWS, *_ROWS, *_ROWS, ctypes.c_uint32, *_ROWS),
    "execute": (*_ROWS, _DOUBLE_P, _Z, *_ROWS, _DOUBLE_P, _Z, *_ROWS, *_ROWS, *_ROWS, *_ROWS,
                *_ROWS, *_ROWS, _Z, _Z, *_ROWS, *_ROWS),
}
_NO_ORDER = (0,) * 13

_CURRENT: ContextVar[CommandAPI | None] = ContextVar("sim_native_command", default=None)


def current() -> CommandAPI | None:
    """The command executor of this context, or None for the Python engine."""
    return _CURRENT.get()


class PartialBatch(RuntimeError):
    """Rust failed after part of the batch had been settled. Do not issue the batch again.

    Orders are settled in runs. Everything in ``settled`` is paid, queued and logged in the
    world. ``unsettled`` has no receipt, and accepted ``retire`` orders were not carried out.
    The tick cannot be completed from here: go on from a snapshot taken before ``World.issue``.
    """

    def __init__(self, cause, settled, unsettled):
        super().__init__(f"{cause}; {len(settled)} orders of this batch are already settled, "
                         f"{len(unsettled)} are not: restore an earlier snapshot, do not retry")
        self.settled, self.unsettled = tuple(settled), tuple(unsettled)


class _Unsupported(Exception):
    """Input that the arrays cannot carry exactly. Raised before anything changes."""


def _pointer(buffer):
    return ctypes.pointer(ctypes.c_int64.from_buffer(buffer)) if buffer else _EMPTY


def _integers(values):
    try:
        out = array("q", values)
    except OverflowError:
        raise _Unsupported("range") from None
    except TypeError:
        raise _Unsupported("type") from None
    if out and (max(out) > LIMIT or min(out) < -LIMIT):
        raise _Unsupported("range")
    return out


def _carries(point):
    """Whether two doubles hold this point exactly."""
    return (type(point) is tuple and len(point) == 2 and all(
        isfinite(v) if type(v) is float else type(v) is int and -LIMIT <= v <= LIMIT for v in point))


def _overridden(w):
    """A subclass or instance with its own command path keeps it."""
    from ..world import World
    return any(getattr(type(w), name) is not getattr(World, name) or name in vars(w)
               for name in ("_install", "_command", "_issue"))


class _Pack:
    """The tables for one run of orders. Reads the world, never changes it."""

    def __init__(self, w):
        self.w = w
        self.seats = {owner: i for i, owner in enumerate(w.players)}
        self.orders, self.order_points = [], array("d")
        self.units, self.unit_points, self.full = {}, {}, set()
        self.items, self.nodes = {"": 0}, {0: 0}
        self.sites, self.sighted = [], set()
        self.researchers, self.farmers = set(), set()
        self.locks = {}

    def item(self, name):
        return self.items.setdefault(name, len(self.items))

    def node(self, uid):
        # Farm nodes have ids beyond 64 bits, so nodes travel as small keys.
        return self.nodes.setdefault(uid, len(self.nodes))

    def unit(self, u, full=True):
        """Add one row. Attributes are only looked up when a rule may read them."""
        if u.id in self.full or not full and u.id in self.units:
            return
        flags = hold = 0
        if full:
            self.full.add(u.id)
            spec = self.w.spec(u)
            hold = spec.transport or spec.garrison
            flags = (MOBILE * bool(spec.speed) | FOOTPRINT * bool(spec.footprint)
                     | ARMED * bool(spec.attack) | GATHERS * bool(spec.gathers)
                     | TRANSPORT * bool(spec.transport) | WATER * (spec.medium == "water"))
        flags |= (CARGO * bool(u.cargo) | RETURNING * bool(u.returning)
                  | SUPPLY * (u.kind in self.w.rules.supplies))
        o = u.order
        # The Python rules accept fields that no array holds, such as idle(item=[]). They stay in
        # the world, so check the standing order as strictly as ``issue`` checks a new one.
        verb = _CODES.get(o.verb, -1) if type(o) is Order and type(o.verb) is str else -1
        target, item, at, xy = 0, -1, 0, (0., 0.)
        if verb > 0:
            if (type(o.target) is not int or type(o.item) is not str
                    or type(o.actor) is not int or o.actor != u.id):
                raise _Unsupported("order")
            target = self.node(o.target) if o.verb == "gather" else o.target
            if o.point is None or _carries(o.point):
                item = self.item(o.item)
                if o.point is not None:
                    at, xy = 1, o.point
            # Otherwise item -1 differs from every order these arrays can hold.
        pop, head, spent = 0, -1, (0, 0, 0, 0)
        if u.queue:
            job = u.queue[0]
            pop, head, spent = job.pop, self.item(job.item), job.spent
        self.units[u.id] = (
            u.id, self.seats[u.owner], u.inside, u.builders_needed, u.capacity_used, len(u.queue),
            flags, hold, self.node(u.resource_id), self.node(u.mine), verb, target, at, item,
            pop, head, *spent)
        self.unit_points[u.id] = xy

    def unlocked(self, p, item):
        key = p.slot.id, item.name
        if key not in self.locks:
            self.locks[key] = economy.unlocked(self.w, p, item)
        return self.locks[key]

    def add(self, owner, o, conflict):
        if conflict:
            self.orders.append((self.seats[owner], 0, 0, 0, 0, 0, 1, *_NO_ORDER[7:]))
            self.order_points.extend((0., 0.))
            return
        w = self.w
        p, u = w.players[owner], w.units.get(o.actor)
        facts, pop, price = 0, 0, (0, 0, 0, 0)
        if u is not None:
            available = u.owner == owner and not u.inside and not p.defeated
            self.unit(u, available)
            if available and (rule := _FACTS.get(o.verb)) is not None:
                facts, pop, price = rule(self, p, u, o)
        target = self.node(o.target) if o.verb == "gather" else o.target
        self.orders.append((self.seats[owner], o.actor, _CODES.get(o.verb, 0), target,
                            o.point is not None, self.item(o.item), 0, facts, pop, *price))
        self.order_points.extend(o.point or (0., 0.))

    # ----- facts, one method per verb. Each stops where the Python rule stops. ------

    def attack(self, p, u, o):
        w, facts = self.w, 0
        self.sighted.add(u.owner)
        target = w.units.get(o.target) if o.target in p.visible else None
        if target is not None:
            self.unit(target)
            if not w.allied(u.owner, target.owner):
                facts = HOSTILE | TARGETABLE * combat.can_target(w.spec(u), w.spec(target))
        return facts, 0, (0, 0, 0, 0)

    def produce(self, p, u, o):
        if o.verb == "research":
            self.researchers.add(u.owner)
            item, pop = p.definitions.get(o.item), 0
            known = item and not (item.new_age and item.age != p.age)
        else:
            item = p.types.get(o.item)
            known = item and not item.footprint and economy.upgraded(self.w, p, o.item) == o.item
            pop = item.pop if known else 0
        if not known:
            return 0, 0, (0, 0, 0, 0)
        facts = (ITEM | OWNED * (o.verb == "research" and o.item in p.techs)
                 | PRODUCES * (u.kind in producers(item, p.aliases))
                 | UNLOCKED * self.unlocked(p, item))
        return facts, pop, item.cost

    def gather(self, p, u, o):
        w, spec = self.w, self.w.spec(u)
        row, facts = p.resources.get(o.target), 0
        if row:
            node = w.nodes[o.target]
            harvest = economy._tracked(w, node)
            allowed = (harvest.allowed(w, u, node) if harvest is not None
                       else row[1] in spec.gathers and row[4] == spec.medium)
            facts = GATHERABLE * bool(allowed) | FARM * bool(node.farm) | STOCKED * bool(row[3])
            if node.farm:
                self.farmers.add(u.owner)
        return facts, 0, (0, 0, 0, 0)

    def drop(self, p, u, o):
        w, spec = self.w, self.w.spec(u)
        depot = u.cargo and spec.gathers and any(
            v.owner == u.owner and not v.builders_needed and w.spec(v).medium == spec.medium
            and u.cargo_kind in w.spec(v).accepts for v in w.units.values())
        return DEPOT * bool(depot), 0, (0, 0, 0, 0)

    def build(self, p, u, o):
        w, free = self.w, (0, 0, 0, 0)
        item = p.types.get(o.item)
        if not item or not item.footprint:
            return 0, 0, free
        facts = (ITEM | UNLOCKED * self.unlocked(p, item)
                 | CAN_BUILD * bool(economy._can_build(w, u, item)))
        if not w.grid.contains(o.point):
            return facts, 0, free
        facts |= IN_SIGHT * (hypot(u.x - o.point[0], u.y - o.point[1]) <= w.spec(u).sight)
        try:
            cells = w.grid.footprint(o.point, item.dimensions)
        except ValueError:
            return facts, 0, free
        for x, y in cells:
            self.sites += len(self.orders), x, y
        facts |= (ALIGNED | TERRAIN * all(w.grid.buildable(x, y, item.medium) for x, y in cells)
                  | SHORE * (item.medium != "water" or economy._water_supply(w, item) or any(
                      w.grid.open(x+dx, y+dy, "land") for x, y in cells for dx, dy in CARDINAL)))
        return facts, 0, item.cost

    def renew(self, p, u, o):
        w, free = self.w, (0, 0, 0, 0)
        field = w.units.get(o.target)
        if field is None:
            return 0, 0, free
        self.unit(field, field.owner == u.owner)
        if (field.owner != u.owner or field.builders_needed or not field.resource_id
                or field.kind not in w.rules.supplies):
            return 0, 0, free
        self.farmers.add(u.owner)
        node, item, spec = w.nodes[field.resource_id], w.spec(field), w.spec(u)
        spent = (not node.amount and economy._can_build(w, u, item, field)
                 and node.kind in spec.gathers and item.medium == spec.medium)
        return SPENT * bool(spent) | UNLOCKED * self.unlocked(p, item), 0, item.cost

    def host(self, p, u, o):
        w, facts = self.w, 0
        other = w.units.get(o.target)
        if other is not None:
            own = other.owner == u.owner
            self.unit(other, own)
            if own and o.verb == "finish" and other.builders_needed:
                facts = CAN_BUILD * bool(economy._can_build(w, u, w.spec(other), other))
        return facts, 0, (0, 0, 0, 0)

    # ----- tables -------------------------------------------------------------------

    def tables(self):
        w, seats = self.w, self.seats
        rows, visible = [], []
        for owner, p in w.players.items():
            start = len(visible)
            if owner in self.sighted:
                visible.extend(p.visible)
            rows.extend((p.defeated, p.limit, p.pop, p.reserved, *p.stock, start, len(visible)))
        jobs, claims, blockers = [], [], []
        if self.researchers or self.farmers:
            for u in w.units.values():
                if u.owner in self.researchers:
                    for job in u.queue:
                        jobs += seats[u.owner], self.item(job.item)
                if u.owner in self.farmers and u.order.verb == "gather":
                    claims += seats[u.owner], u.id, self.node(u.order.target)
        if self.sites:
            for u in w.units.values():
                if not u.inside:
                    blockers += floor(u.x), floor(u.y)
            for n in w.nodes.values():
                if n.amount:
                    blockers += floor(n.pos[0]), floor(n.pos[1])
        return (_integers(v for row in self.orders for v in row), self.order_points,
                _integers(v for row in self.units.values() for v in row),
                array("d", (v for xy in self.unit_points.values() for v in xy)),
                *map(_integers, (rows, visible, jobs, claims, self.sites, blockers)))


_FACTS = {"attack": _Pack.attack, "train": _Pack.produce, "research": _Pack.produce,
          "gather": _Pack.gather, "drop": _Pack.drop, "build": _Pack.build, "renew": _Pack.renew,
          "finish": _Pack.host, "board": _Pack.host}


class CommandAPI:
    """Bound command functions with counters for calls, settled orders and fallbacks."""

    def __init__(self, path, functions):
        self._path = path
        self._schedule, self._execute = functions["schedule"], functions["execute"]
        self._calls = {"schedule": 0, "execute": 0}
        self._native, self._python, self._actions = Counter(), Counter(), Counter()

    @property
    def path(self):
        return self._path

    @property
    def calls(self):
        """Calls that reached Rust. Loading the library alone leaves them at 0."""
        return dict(self._calls)

    def report(self):
        """Orders by engine: ``native[verb][outcome]`` and ``python[cause][verb][outcome]``.
        An accepted order counts as ``accepted``, a rejected one under its reason.
        ``transitions`` counts what Rust told the world to do for its accepted orders."""
        native, python = {}, {}
        for (verb, outcome), n in sorted(self._native.items()):
            native.setdefault(verb, {})[outcome] = n
        for (cause, verb, outcome), n in sorted(self._python.items()):
            python.setdefault(cause, {}).setdefault(verb, {})[outcome] = n
        return dict(version=COMMAND_VERSION, calls=self.calls, native=native, python=python,
                    transitions=dict(sorted(self._actions.items())))

    # ----- Rust calls ---------------------------------------------------------------

    def _run_schedule(self, requests, seats, handles, settings):
        n = len(requests) // 5
        out = _ZERO * (4 * n)
        self._calls["schedule"] += 1
        rc = self._schedule(_pointer(requests), len(requests), _pointer(seats), len(seats),
                            _pointer(handles), len(handles), settings, _pointer(out), len(out))
        if rc != 1:
            raise RuntimeError(f"aoes_command_schedule failed (status {rc!r})")
        settle, targets, conflicts, receipts = out[:n], out[n:2*n], out[2*n:3*n], out[3*n:]
        if not sorted(settle) == sorted(receipts) == list(range(n)):
            raise RuntimeError("aoes_command_schedule returned an incomplete order")
        return settle, targets, conflicts, receipts

    def _run_execute(self, tables, grid, seats):
        orders, order_points, units, unit_points, *rest = tables
        n = len(orders) // 13
        out, ledger = _ZERO * (2 * n), _ZERO * (5 * seats)
        args = [_pointer(orders), len(orders), _double_ptr(order_points), len(order_points),
                _pointer(units), len(units), _double_ptr(unit_points), len(unit_points)]
        for table in rest:
            args += _pointer(table), len(table)
        self._calls["execute"] += 1
        done = self._execute(*args, grid.width, grid.height, _pointer(out), len(out),
                             _pointer(ledger), len(ledger))
        if not 1 <= done <= n:
            raise RuntimeError(f"aoes_command_execute failed (status {done!r})")
        rows = [(out[2*i], out[2*i+1]) for i in range(done)]
        if not all(0 <= reason < len(REASONS) and 0 <= action < len(ACTIONS) for reason, action in rows):
            raise RuntimeError("aoes_command_execute returned an unknown verdict")
        return rows, ledger

    # ----- World.issue --------------------------------------------------------------

    def issue(self, w, intents):
        """Same receipts, events and state as ``World._issue``."""
        if w.outcome is not None:
            raise ValueError("closed world")
        w._refresh()
        batch, cause = {}, "override" if _overridden(w) else ""
        for owner, orders in intents.items():
            if owner not in w.players:
                raise ValueError(f"unknown player {owner}")
            row = batch[owner] = []
            if type(owner) is not int:
                cause = cause or "type"
            for o in orders:
                if not isinstance(o, Order):
                    raise TypeError("expected Order")
                if o.point is not None:
                    o = Order(o.actor, o.verb, o.target, tuple(o.point), o.item)
                row.append(o)
                if (type(o) not in (Order, Tribute) or type(o.actor) is not int
                        or type(o.target) is not int or type(o.verb) is not str
                        or type(o.item) is not str):
                    cause = cause or "type"
        pending = [(owner, o) for owner, row in batch.items() for o in row]
        if not pending:
            return w._issue(batch)
        if not cause:
            try:
                scheduled = self._plan(w, batch, pending)
            except _Unsupported as exc:
                cause = str(exc)
        if cause:
            receipts = w._issue(batch)
            # Receipts keep each seat's order, so they pair up seat by seat.
            replies = {owner: iter([r[2] for r in receipts if r[0] == owner]) for owner in batch}
            for owner, o in pending:
                self._count(cause, o, next(replies[owner]))
            return receipts
        return self._settle(w, *scheduled)

    def _plan(self, w, batch, pending):
        """Resolve handles, conflicts and order in Rust. Returns ``(sequence, receipts)``."""
        if w._separate_exits(pending):
            # ABI v1 has one primary channel per building. Keep the whole batch
            # in the reference executor so serials and occupied exits stay ordered.
            raise _Unsupported("passenger-exits")
        index = {owner: i for i, owner in enumerate(batch)}
        rank = (None if w.order_origins is None
                else contention.ranks(w.order_origins, w.seed, w.tick))
        seats, sites, handles = [], {}, []
        for owner, row in batch.items():
            p, verbs = w.players[owner], {o.verb for o in row}
            sites[owner] = tuple(p.resources) if "gather" in verbs else ()
            seats += owner, owner if rank is None else rank[owner], len(sites[owner])
            if "attack" in verbs:
                # Only the handles this batch names. The seat may know thousands.
                for handle in {o.target for o in row if o.verb == "attack"} & p.identities.keys():
                    handles += index[owner], handle, p.identities[handle]
        requests = []
        for owner, o in pending:
            requests += (index[owner], o.actor, _CODES.get(o.verb, 0), o.target,
                         isinstance(o, Tribute))
        modules = w.systems
        settings = 0 if modules is None else (
            bool(modules.posture) | bool(modules.shelter) << 1
            | bool(w.construction and w.construction.independent_rally) << 2)
        settle, targets, conflicts, receipts = self._run_schedule(
            _integers(requests), _integers(seats), _integers(handles), settings)
        sequence = []
        for i in settle:
            owner, o = pending[i]
            if o.verb == "attack" and targets[i] != o.target:
                o = Order(o.actor, o.verb, targets[i], o.point, o.item)
            elif o.verb == "gather":
                site = sites[owner][targets[i]] if targets[i] >= 0 else 0
                o = Order(o.actor, o.verb, site, o.point, o.item)
            sequence.append((owner, o, bool(conflicts[i])))
        return sequence, receipts

    def _settle(self, w, sequence, receipts):
        reasons, retired, serials = [], [], []
        while (start := len(reasons)) < len(sequence):
            owner, o, conflict = sequence[start]
            cause = "" if conflict else self._outside(w, o)
            if not cause:
                pack, end = _Pack(w), start
                try:
                    while end < len(sequence):
                        owner, o, conflict = sequence[end]
                        if end > start and not conflict and self._outside(w, o):
                            break
                        pack.add(owner, o, conflict)
                        end += 1
                    tables = pack.tables()
                except _Unsupported as exc:
                    # Nothing ran yet. The first order goes to Python, the rest get a new try.
                    owner, o, conflict = sequence[start]
                    cause = str(exc)
                else:
                    touched = bool(reasons)
                    try:
                        rows, ledger = self._run_execute(tables, w.grid, len(w.players))
                        touched = True
                        for (reason, action), (owner, o, _) in zip(rows, sequence[start:]):
                            reason = REASONS[reason]
                            if not reason:
                                self._apply(w, owner, o, ACTIONS[action])
                                self._actions[ACTIONS[action]] += 1
                            self._native[o.verb, reason or "accepted"] += 1
                            self._record(w, owner, o, reason, reasons, retired, serials)
                        booked = [v for p in w.players.values() for v in (p.reserved, *p.stock)]
                        if booked != ledger.tolist():
                            raise RuntimeError("native command ledger differs from the world")
                    except Exception as exc:
                        if not touched:
                            raise   # The world is as it was before the call.
                        done = [(owner, o, r) for (owner, o, _), r in zip(sequence, reasons)]
                        raise PartialBatch(exc, done, [r[:2] for r in sequence[len(done):]]) from exc
                    continue
            reason = "conflict" if conflict else w._install(owner, o)
            self._count(cause, o, reason)
            self._record(w, owner, o, reason, reasons, retired, serials)
        # Retire only after validating simultaneous commands against frozen sight.
        for actor in retired:
            if actor in w.units:
                w.kill(w.units[actor], 0, reason="retired")
        if w._auras:
            w._aura_specs = None
        return tuple(Row.of(sequence[i][0], sequence[i][1].actor, reasons[i], serials[i]) for i in receipts)

    def _count(self, cause, o, reason):
        self._python[cause, str(o.verb), reason or "accepted"] += 1

    @staticmethod
    def _record(w, owner, o, reason, reasons, retired, serials):
        reasons.append(reason)
        if o.verb == "retire" and not reason:
            retired.append(o.actor)
        serials.append(None if reason else w.commissioned(o))
        w.event("rejected" if reason else "accepted", o.actor, owner=owner, verb=o.verb,
                target=o.target, point=o.point, item=o.item, reason=reason)

    @staticmethod
    def _outside(w, o):
        """Why this order runs in Python, or an empty string."""
        modules = w.systems
        if modules is not None:
            if modules.livestock and o.actor < 0:
                return "livestock"
            if o.verb in modules.verbs:
                return "module"
            if modules.fortifications and o.verb == "build":
                return "fortifications"
        if o.verb == "unload":
            return "unload"
        if o.point is not None and not _carries(o.point):
            return "point"
        if o.verb == "gather" and o.target and o.target not in w.nodes:
            return "stale_node"
        if o.verb == "renew":
            field = w.units.get(o.target)
            if field is not None and field.resource_id and field.resource_id not in w.nodes:
                return "stale_node"
        return ""

    @staticmethod
    def _apply(w, owner, o, action):
        """Carry out one accepted transition through the shared state helpers."""
        p, u = w.players[owner], w.units[o.actor]
        before = u.order

        def pay(item):
            if not economy._pay(p, item.cost):
                raise RuntimeError("native command executor approved an unaffordable order")

        if action in ("assign", "aim", "gather", "gather_reset", "assign_return", "board"):
            if action == "board" and (shelter := economy._system(w, "shelter")):
                shelter.remember(w, u, w.units[o.target])
            u.assign(o)
        if action == "aim":
            u.last_target = w.units[o.target].pos
        elif action == "gather_reset":
            u.work, u.mine = 0, o.target
        elif action in ("return", "assign_return"):
            u.path.clear()
            u.path_goal = ()
            u.returning = True
        elif action == "enqueue":
            item = (p.definitions if o.verb == "research" else p.types)[o.item]
            pay(item)
            economy._enqueue(w, p, u, o.item, item, 0 if o.verb == "research" else item.pop)
        elif action == "dequeue":
            economy._cancel_head(w, p, u)
        elif action == "foundation":
            item = p.types[o.item]
            pay(item)
            economy._place_foundation(w, u, o, item)
        elif action == "renew":
            field = w.units[o.target]
            item = w.spec(field)
            pay(item)
            economy._start_renewal(w, u, field, item)
        if w.systems is not None:
            w.systems.replaced(w, u, before)


@contextmanager
def use_commands(path):
    """Load a trusted local absolute library and settle ``World.issue`` with it in the block."""
    path = _validate_path(path)
    lib = ctypes.CDLL(path)
    versions = []
    for name in ("aoes_version", "aoes_command_version"):
        version = getattr(lib, name, None)
        if version is None:
            raise RuntimeError(f"native library has no {name}: build one with command execution")
        version.argtypes, version.restype = (), ctypes.c_uint32
        versions.append(version())
    if versions != [ABI_VERSION, COMMAND_VERSION]:
        raise RuntimeError(f"unsupported native versions: expected {[ABI_VERSION, COMMAND_VERSION]}, "
                           f"got {versions}")
    functions = {}
    for name, argtypes in _SIGNATURES.items():
        fn = functions[name] = getattr(lib, "aoes_command_" + name)
        fn.argtypes, fn.restype = argtypes, ctypes.c_int32
    api = CommandAPI(path, functions)
    token = _CURRENT.set(api)
    try:
        yield api
    finally:
        _CURRENT.reset(token)
