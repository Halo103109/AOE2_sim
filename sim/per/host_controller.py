"""Bind expanded scripts to the public view of one seat in a simulation."""
from __future__ import annotations

from copy import copy, deepcopy
from dataclasses import fields
from operator import attrgetter

from .. import model
from ..aid import AidView
from ..exchange import Quote
from ..match import openings
from ..model import View
from ..objectives import ObjectiveView, RelicView, SiteView
from ..relations import RelationView
from ..rules import Spec, Tech
from ..settlement import Governor
from .bindings import Seat
from .controller import Scan, public_seat
from .host_loader import Script
from .host_catalog import _ATOMS, Catalog, LABOR, private_copy
from .host_services import Services
from .host_groups import GROUP_CONSTANTS
from .host_accounting import decisions
from .host_scenario import symbols
from .host_vm import Machine


# Frozen, slotted observation records. Exact types only: a subclass may add state.
_RECORDS = {kind: attrgetter(*(f.name for f in fields(kind))) for kind in (
    model.View, model.SystemsView, model.LivestockView, model.IncomingView,
    model.LivestockIncomingView, model.ThreatView, model.LivestockThreatView,
    model.ReactionView, model.LivestockReactionView,
    model.Own, model.ProjectileOwn, model.StanceOwn, model.StanceProjectileOwn,
    model.Order, model.Tribute, model.Contact,
    RelationView, AidView, ObjectiveView, SiteView, RelicView)}
_ROWS = frozenset({tuple, frozenset, Quote})
_ENTRIES = _ATOMS | {Spec, Tech}


def deeply_immutable(value):
    """Whether every value reachable from an observation is known to be immutable.

    An annotation does not prove this: a caller can build a View around a list.
    Unknown types answer False, so the caller must make a private copy.
    """
    layer = (value,)
    while layer:
        below = []
        for item in layer:
            kind = type(item)
            if kind in _ATOMS:
                continue
            read = _RECORDS.get(kind)
            if read is not None:
                below += read(item)
            elif kind not in _ROWS:
                return False
            elif not _ATOMS.issuperset(map(type, item)):
                below += item
        layer = below
    return True


class HostController:
    """Stateful policy. No live World, referee callbacks or fallback opponent."""

    def __init__(self, script, seat, *, rules=None, book=None, seed=0, budget=3_000_000,
                 trace=128, auto_gather=False, allow_approximate=False, detail=False,
                 constants=None, catalog=None, batch_misses=True, taunts=()):
        if not isinstance(script, Script) or not isinstance(seat, Seat):
            raise TypeError("expected an expanded Script and a public Seat")
        if not all(type(v) is bool for v in (auto_gather, allow_approximate, detail, batch_misses)):
            raise TypeError("expected boolean service options")
        self.script, self.seat = script, seat
        self.seed, self.budget, self.trace = seed, budget, trace
        self.auto_gather, self.allow_approximate, self.detail = auto_gather, allow_approximate, detail
        self.batch_misses = batch_misses
        # Immutable input schedule for this recipient. Source IDs are seats,
        # independent of any custom lobby-number mapping.
        inbound = []
        for value in taunts:
            if (not isinstance(value, (tuple, list)) or len(value) != 3
                    or any(type(i) is not int for i in value)):
                raise ValueError("expected (tick, sender seat, taunt id)")
            tick, sender, code = value
            if tick < 0 or sender == seat.owner or sender not in seat.ids or not 1 <= code <= 255:
                raise ValueError("invalid taunt time, sender or id")
            inbound.append((tick, sender, code))
        self.taunts = tuple(sorted(inbound))
        self.constants = dict(constants or {})
        if any(not isinstance(k, str) or k.lower() != k or type(v) is not int
               or not -(2**31) <= v < 2**31 for k, v in self.constants.items()):
            raise ValueError("expected lowercase constant names and signed integers")
        self.catalog = catalog or Catalog(rules)
        if rules is not None and rules is not self.catalog.rules:
            raise ValueError("controller and catalog must use the same rules")
        self.rules = self.catalog.rules
        config = deepcopy(openings(book))
        self.script_groups = config.get("script_groups", False)
        if type(self.script_groups) is not bool:
            raise ValueError("expected boolean script_groups")
        if self.script_groups:
            self.constants = GROUP_CONSTANTS | self.constants
        construction = (config.get("systems") or {}).get("construction") or {}
        self.independent_rally = construction.get("independent_rally") is True
        config.setdefault("economy", {})["siege_reserve"] = False
        # Shared helper supplies worker allocation and legal site searches only.
        self.support = Governor(seat.grid.rows, self.rules, config, config["default"],
                                seat.home, (), seat.cap, seat.facing)
        self.name = "host-" + script.digest[:12]
        self.names, self.civilizations = {}, {}
        self.reset()

    def __deepcopy__(self, memo):
        # Keep every mutable value (including the VM) private. The shortcuts
        # below share or bulk-copy only what they have checked on this copy.
        other = object.__new__(type(self))
        memo[id(self)] = other
        # Large, flat tuple of rule indices, replaced after each scan.
        memo[id(self.fired)] = self.fired
        if self.last_view is not None and deeply_immutable(self.last_view):
            memo.setdefault(id(self.last_view), self.last_view)
        # Nested settings. Governor.config stays an alias into its own book.
        private_copy(self.support.book, memo)
        if self._profile is not None:
            # Types and technologies in a derived profile are frozen Specs.
            memo[id(self._profile)] = tuple(
                copy(part) if type(part) is dict and _ENTRIES.issuperset(map(type, part.values()))
                else private_copy(part, memo) for part in self._profile)
        other.__dict__ = deepcopy(self.__dict__, memo)
        return other

    def reset(self):
        self.machine = Machine(self.script, seat=self.seat.ids[self.seat.owner], seed=self.seed,
                               budget=self.budget, trace=self.trace)
        self._profile, self.last_view = None, None
        self._pending = None
        self.approximation_counts, self.first_approximation = {}, {}
        self.fired = self.blocked = self.orders = ()
        self.assisted = self.scout_orders = self.site_orders = frozenset()
        self.retreat_orders = self.builder_orders = frozenset()
        self.group_orders = {}
        self.reaction_orders = {}
        self.steps = self.xs_calls = self.batched = 0

    @property
    def state(self):
        return self.machine.state

    @property
    def goals(self):
        return self.state.goals

    @property
    def strategic(self):
        return self.state.strategic

    @property
    def timers(self):
        return self.state.timers

    @property
    def disabled(self):
        return self.state.disabled

    def acknowledge(self, tick, receipts):
        """Apply this scan's own receipts once, before the next scan.

        ScriptMatch and probe call this automatically. Direct callers pass
        the rows for this seat from World.issue in the same order as the batch.
        """
        if (self._pending is None or type(tick) is not int or tick != self.last_view.tick):
            raise ValueError("expected receipts for the pending scan")
        accepted = decisions(self.seat.owner, self.orders, receipts)
        self._pending.settle(self.state.memory, accepted)
        self._pending = None

    def allocate_idle(self, view: View):
        """Optional labor pass between scans. No PER execution or strategic decisions.

        Require an explicit positive resource share from the last committed scan.
        Never cancel work, steer moving workers or turn a zero-share plan into one.
        Only the helper's assignment history changes, not the script registers.
        """
        if not isinstance(view, View):
            raise TypeError("only a seat View is accepted")
        self.seat.check(view)
        if not self.auto_gather or self.last_view is None:
            return ()
        if view.hz != self.last_view.hz or view.tick <= self.last_view.tick:
            raise ValueError("expected an observation strictly after the last rule scan")
        weights = {LABOR[i]: self.strategic[i] for i in range(117, 121) if i in self.strategic}
        if not any(value > 0 for value in weights.values()):
            return ()
        idle = {u.id for u in view.own if u.finished and not u.inside and not u.cargo
                and u.order.verb == "idle" and self.rules.types[u.kind].gathers
                and (self.rules.types[u.kind].medium == "land" or self.strategic.get(117, 0) > 0)}
        idle.difference_update(self.state.memory.get("approaches", {}))
        if not idle:
            return ()
        bank = Scan(self, view).frame
        bank.sn.update(weights)
        bank.sent.update({u.id: None for u in view.own if u.id not in idle})
        bank.gather_unassigned()
        orders = tuple(o for o in bank.sent.values() if o and o.actor in idle and o.verb == "gather")
        if orders:
            self.state.memory.setdefault("helper_orders", {}).update({o.actor: o for o in orders})
        return orders

    def __call__(self, view: View):
        if not isinstance(view, View):
            raise TypeError("only a seat View is accepted")
        self.seat.check(view)
        if self.last_view is not None:
            if view.hz != self.last_view.hz or view.tick < self.last_view.tick:
                raise ValueError("clock changed discontinuously")
            if view.tick == self.last_view.tick:
                if view != self.last_view:
                    raise ValueError("different observations at one tick")
                return self.orders
        scan = Scan(self, view)
        service = Services(scan, self)
        result = self.machine.scan(view.tick * 1000 // view.hz, service, detail=self.detail)
        self._profile, self.last_view = scan.profile, view
        self.steps, self.xs_calls = result.steps, result.xs_calls
        self.batched = result.batched
        self.approximation_counts = dict(result.approximation_counts)
        self.first_approximation = result.first_approximation
        self.fired = tuple(result.fired)
        self.blocked = tuple(scan.frame.failures)
        self.assisted = service.assisted
        self.group_orders = service.group_orders
        self.reaction_orders = service.reaction_orders
        self.scout_orders = frozenset(service.scout_orders)
        self.retreat_orders = frozenset(service.retreat_orders)
        self.builder_orders = frozenset(service.builder_orders)
        self.site_orders = frozenset(service.approaches)
        self.orders = (tuple(o for o in scan.frame.sent.values() if o is not None)
                       + tuple(service.transfers) + tuple(service.hold_updates.values())
                       + tuple(service.rally_updates.values()) + tuple(service.stance_updates.values()))
        self._pending = service.journal.bind(self.orders)
        return self.orders


def for_match(script, config, owner, *, reverse=False, book=None, seed=0, numbers=None,
              humans=(), civ="", **options):
    humans = tuple(humans)
    # Reject reusing another seat's expanded program, even on a reversed map.
    if script.defines or civ:
        symbols(config, owner, humans=humans, numbers=numbers, civ=civ, defines=script.defines)
    if config.civs and config.civs[owner-1]:
        civ = config.civs[owner-1]
    seat, book = public_seat(config, owner, reverse=reverse, book=book, seed=seed,
                             numbers=numbers, humans=humans, civ=civ)
    return HostController(script, seat, book=book, seed=seed, **options)
