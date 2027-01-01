"""Bind expanded scripts to the public view of one seat in a simulation."""
from __future__ import annotations

from copy import copy, deepcopy

from ..match import openings
from ..model import View
from ..settlement import Governor
from .bindings import Seat
from .controller import Scan, public_seat
from .host_loader import Script
from .host_catalog import Catalog, LABOR
from .host_services import Services
from .host_groups import GROUP_CONSTANTS
from .host_accounting import decisions, serials
from . import host_labor
from .host_scenario import symbols
from .host_vm import Machine


# auto_gather=SHARES carries out positive gatherer percentages (SN 117-120) set by the script.
# Unlike True, it never falls back to the opening's plan for a script that sets none.
SHARES = "shares"


def labor(value):
    if type(value) is not bool and value != SHARES:
        raise TypeError("auto_gather is True, False or 'shares'")
    return value


class HostController:
    """Stateful policy. No live World, referee callbacks or fallback opponent."""

    def __init__(self, script, seat, *, rules=None, book=None, seed=0, budget=3_000_000,
                 trace=128, auto_gather=False, allow_approximate=False, detail=False,
                 constants=None, catalog=None, batch_misses=True, taunts=()):
        if not isinstance(script, Script) or not isinstance(seat, Seat):
            raise TypeError("expected an expanded Script and a public Seat")
        if not all(type(v) is bool for v in (allow_approximate, detail, batch_misses)):
            raise TypeError("expected boolean service options")
        labor(auto_gather)
        self.script, self.seat = script, seat
        self.seed, self.budget, self.trace = seed, budget, trace
        self.auto_gather, self.allow_approximate, self.detail = bool(auto_gather), allow_approximate, detail
        self.shares_only = auto_gather == SHARES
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
        if type(config.get("script_board_after_arrival", False)) is not bool:
            raise ValueError("expected boolean script_board_after_arrival")
        if type(config.get("script_building_repair", False)) is not bool:
            raise ValueError("expected boolean script_building_repair")
        if type(config.get("script_local_deposit", False)) is not bool:
            raise ValueError("expected boolean script_local_deposit")
        if type(config.get("script_focus_zero_valid", False)) is not bool:
            raise ValueError("expected boolean script_focus_zero_valid")
        for key in ("script_farm_counts", "script_idle_farm_counts",
                    "script_spent_farm_search", "script_farm_site_renewal", "script_lumber_builders",
                    "script_priority_defaults", "script_gaia_counts", "script_explored_counts",
                    "script_focus_zero_status", "script_enemy_population", "script_seen_unit_count"):
            if type(config.get(key, False)) is not bool:
                raise ValueError(f"expected boolean {key}")
        for key in ("script_explored_counts", "script_focus_zero_status", "script_enemy_population",
                    "script_seen_unit_count"):
            if config.get(key) and not allow_approximate:
                raise ValueError(f"{key} requires approximate mode")
        if config.get("script_focus_zero_status") and config.get("script_focus_zero_valid"):
            raise ValueError("script_focus_zero_status conflicts with script_focus_zero_valid")
        if config.get("script_gaia_counts"):
            # Unbound controllers and scenarios have no generation contract.
            self.gaia_limits = ()
        self.script_groups = config.get("script_groups", False)
        if type(self.script_groups) is not bool:
            raise ValueError("expected boolean script_groups")
        if config.get("script_priority_defaults") and not self.script_groups:
            raise ValueError("script_priority_defaults requires script_groups")
        if self.script_groups:
            self.constants = GROUP_CONSTANTS | self.constants
        construction = (config.get("systems") or {}).get("construction") or {}
        self.independent_rally = construction.get("independent_rally") is True
        config.setdefault("economy", {})["siege_reserve"] = False
        # Shared helper supplies worker allocation and legal site searches only.
        self.support = Governor(seat.grid.rows, self.rules, config, config["default"],
                                seat.home, (), seat.cap, seat.facing)
        self.support.receipts = True
        self.name = "host-" + script.digest[:12]
        self.names, self.civilizations = {}, {}
        self.reset()

    def __deepcopy__(self, memo):
        # Types and technologies in a derived profile are frozen Specs. Copy
        # the six containers, keeping mutable state (including the VM) private.
        other = object.__new__(type(self))
        memo[id(self)] = other
        # Large, flat tuple of rule indices, replaced after each scan.
        memo[id(self.fired)] = self.fired
        if self._profile is not None:
            memo[id(self._profile)] = tuple(copy(part) for part in self._profile)
        other.__dict__ = deepcopy(self.__dict__, memo)
        return other

    def reset(self):
        if self.support.book.get("script_enemy_population"):
            self._last_population = None
        self.machine = Machine(self.script, seat=self.seat.ids[self.seat.owner], seed=self.seed,
                               budget=self.budget, trace=self.trace)
        self._profile, self.last_view = None, None
        self.support.attempts = None
        self._pending = None
        self._manager = None        # (tick, orders) of the last pass between scans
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

    @property
    def labor_receipts(self):
        """Whether helper worker ownership follows real receipts and execution serials.

        Always active for ``auto_gather='shares'`` (even on legacy books without
        ``gather_access``) and for books with ``gather_access``. Legacy books with
        ``auto_gather=True/False`` keep their original bookkeeping unchanged.
        """
        return self.auto_gather and (self.shares_only or self.support.gather_access is not None)

    @property
    def awaiting(self):
        """Tick of the batch that still has no receipts, or None."""
        if self._manager is not None:
            return self._manager[0]
        return None if self._pending is None else self.last_view.tick

    def acknowledge(self, tick, receipts):
        """Apply the receipts of this scan or worker pass once, before the next one.

        ScriptMatch and probe call this automatically. Direct callers pass
        the rows for this seat from World.issue in the same order as the batch,
        and pass the rows themselves: they also hold the place of execution.
        A second or outdated call is an error and changes nothing.
        """
        receipts = tuple(receipts)
        if type(tick) is int and self._manager is not None and tick == self._manager[0]:
            orders = self._manager[1]
            self._employ(tick, orders, decisions(self.seat.owner, orders, receipts), serials(tick, receipts))
            self._manager = None
            return
        if (self._pending is None or type(tick) is not int or tick != self.last_view.tick):
            raise ValueError("expected receipts for the pending scan")
        accepted = decisions(self.seat.owner, self.orders, receipts)
        executed = serials(tick, receipts)
        self._pending.settle(self.state.memory, accepted)
        answers = self._employ(tick, self.orders, accepted, executed)
        if self.auto_gather:
            move_answers = answers if self.labor_receipts else host_labor.replies(self.orders, accepted, executed)
            host_labor.settle_moves(self.state.memory, tick, move_answers)
        if self.support.attempts:       # only a scan moves workers to another site
            self.support.attempts.settle(answers)
        self._pending = None

    def _employ(self, tick, orders, accepted, executed):
        """Whom the helper directs follows the receipts. Returns the answer for every actor."""
        if not self.labor_receipts:
            return {}
        answers = host_labor.replies(orders, accepted, executed)
        host_labor.settle(self.state.memory, tick, answers)
        return answers

    def allocate_idle(self, view: View):
        """Optional labor pass between scans. No PER execution or strategic decisions.

        Require an explicit positive resource share from the last committed scan.
        Never cancel work, steer moving workers or turn a zero-share plan into one.
        Only the helper's assignment history changes, not the script registers.
        Pass the receipts to acknowledge() with this view's tick, as after a scan.
        """
        orders = self._allocate(view)
        self._manager = view.tick, orders
        return orders

    def _allocate(self, view):
        if not isinstance(view, View):
            raise TypeError("only a seat View is accepted")
        self.seat.check(view)
        if not self.auto_gather or self.last_view is None:
            return ()
        if view.hz != self.last_view.hz or view.tick <= self.last_view.tick:
            raise ValueError("expected an observation strictly after the last rule scan")
        receipts = self.labor_receipts
        if receipts:
            host_labor.refresh(self.state.memory, view)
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
        if receipts:
            host_labor.propose(self.state.memory, view, {o.actor: o for o in orders})
        elif orders:
            self.state.memory.setdefault("helper_orders", {}).update({o.actor: o for o in orders})
        return orders

    def _population_input(self, view, population):
        """A research-only scalar per active opponent, never another seat's View."""
        if not self.support.book.get("script_enemy_population"):
            if population is not None:
                raise ValueError("unexpected enemy population input")
            return
        if (not self.allow_approximate or type(population) is not tuple or len(population) != 3
                or type(population[0]) is not int or type(population[1]) is not int
                or population[:2] != (view.owner, view.tick) or type(population[2]) is not tuple):
            raise ValueError("expected enemy population for this seat and tick")
        seats = tuple(p for p in view.active_players if p != view.owner and p not in view.allies)
        rows = population[2]
        if (len(rows) != len(seats)
                or any(type(row) is not tuple or len(row) != 2 or type(row[0]) is not int
                       or row[0] != p or type(row[1]) is not int or not 0 <= row[1] < 2**31
                       for row, p in zip(rows, seats))):
            raise ValueError("invalid enemy population rows")
        if (self.last_view is not None and view.tick == self.last_view.tick
                and population != self._last_population):
            raise ValueError("different enemy population at one tick")

    def __call__(self, view: View, *, population=None):
        if not isinstance(view, View):
            raise TypeError("only a seat View is accepted")
        self.seat.check(view)
        self._population_input(view, population)
        if self.last_view is not None:
            if view.hz != self.last_view.hz or view.tick < self.last_view.tick:
                raise ValueError("clock changed discontinuously")
            if view.tick == self.last_view.tick:
                if view != self.last_view:
                    raise ValueError("different observations at one tick")
                return self.orders
        scan = Scan(self, view)
        service = Services(scan, self)
        if population is not None:
            service.enemy_population = dict(population[2])
        result = self.machine.scan(view.tick * 1000 // view.hz, service, detail=self.detail)
        if population is not None:
            self._last_population = population
        self._profile, self.last_view = scan.profile, view
        scan.frame.commit(self.support)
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
        self._manager = None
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
