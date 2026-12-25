"""Transactional world operations. Only observe one player's View and public terrain."""
from __future__ import annotations

from .host_catalog import LABOR
from .host_scenario import civ_name
from .host_points import Points
from .host_economy import Economy
from .host_facts import Facts
from .host_events import Events
from .host_reactions import react
from .host_groups import Groups, assign
from .host_objects import Objects
from .host_search import Search
from .host_orders import Orders
from .host_scout import Scouts
from . import host_labor
from .host_diplomacy import Diplomacy
from .language import ScriptError


_MODULES = (Points, Economy, Facts, Events, Objects, Search, Orders, Scouts, Diplomacy, Groups)
# Preserve first matching module, including commands valid in both positions.
_DISPATCH = {(fact, op): (module, width)
             for module in reversed(_MODULES) for fact in (False, True)
             for op, width in (module.facts if fact else module.actions).items()}


class Services(Points, Economy, Facts, Events, Objects, Search, Orders, Scouts, Diplomacy, Groups):
    modules = _MODULES
    static_constants = True
    native_registers = True     # see sim.native.ai.adapted; every module reads f.goals and f.sn

    def __init__(self, scan, controller):
        self.scan, self.view, self.seat = scan, scan.view, scan.seat
        self.bank, self.grid = scan.frame, scan.seat.grid
        self.catalog = controller.catalog
        self.seed = controller.seed
        self.script_groups = controller.script_groups
        self.taunts = controller.taunts
        self.constants = self.catalog.constants | {"max-players": max(self.seat.players)} | controller.constants
        self.allow_approximate = controller.allow_approximate
        self.auto_gather = controller.auto_gather
        self.shares_only = controller.shares_only
        self.batch_misses = controller.batch_misses
        # Books with gather_access direct workers by receipts. Others keep their old bookkeeping.
        self.receipts = self.auto_gather and controller.support.gather_access is not None
        self.own = {u.id: u for u in self.view.own}
        self.town_targets = None
        # Only the observer's public scoreboard. Never inspect another seat's View.
        self.public_roster = {k: (civ, age, entered) for k, civ, age, entered
                              in getattr(self.view, "public_roster", ())}
        self.transfers = []
        self.hold_updates = {}
        self.stance_updates = {}
        self.posture = "posture" in getattr(self.view, "modules", ())
        self.independent_rally = controller.independent_rally
        self.rally_updates = {}
        self.rally_targets = {}
        self._names = {}

    @classmethod
    def supports(cls, side, row):
        return any(row[0] in (module.facts if side == "fact" else module.actions)
                   for module in cls.modules)

    @classmethod
    def operand_count(cls, side, row):
        handler = _DISPATCH.get((side == "fact", row[0]))
        return handler[1] if handler else None

    def begin(self, f):
        self.mem = f.state.memory
        self.mem.setdefault("point", tuple(self.seat.home))
        if self.mem.get("age") != self.view.age:
            self.mem.update(age=self.view.age, age_since=f.seconds)
        if self.receipts:
            host_labor.refresh(self.mem, self.view)
        self.prepare_groups(f)
        self.prepare_objects(f)
        self.prepare_search(f)
        self.prepare_scouts()
        self.prepare_points(f)
        self.prepare_economy(f)
        self.start_foundations(f)
        self.prepare_events(f)
        self.mem.setdefault("starting_age", self.view.age-1)

    def sync(self, f):
        self.bank.sn.update({name: f.sn[i] for i, name in LABOR.items() if i in f.sn})

    def finish(self, f):
        self.remember_scout_moves()
        self.staff_foundations(f)
        self.mem["remaining"] = self.quoted_stock()
        self.assisted = frozenset()
        claims = {}
        if self.auto_gather:
            self.sync(f)
            sent = self.bank.sent
            previous = self.mem.get("helper_orders", {})
            retained, protected = {}, set()
            for u in self.view.own:
                if u.id in sent or not self.bank.types[u.kind].gathers:
                    continue
                # With receipts, begin() has already dropped whatever is not the helper's any more.
                if u.order == previous.get(u.id):
                    retained[u.id] = u.order
                elif u.order.verb != "idle":
                    # A manual assignment outlives the scan that issued it.
                    # Never cancel or redirect it to satisfy helper quotas.
                    sent[u.id] = None
                    protected.add(u.id)
            prior = set(sent)
            # A script may turn off allocation by clearing the active shares.
            # The helper must not convert its previous assignments to idle.
            # No weighting instructions at all keep the legacy default plan.
            weights = [f.sn[k] for k in range(117, 121) if k in f.sn]
            if max(weights) > 0 if weights else not self.shares_only:
                if self.shares_only:
                    # The shares are the script's. Which worker takes which site is ours.
                    f.approximate("labor:gatherer-shares")
                self.bank.gather_unassigned()
            self.assisted = frozenset(sent.keys() - prior)
            for actor in protected:
                del sent[actor]
            claims = {actor: sent[actor] for actor in self.assisted if sent[actor] is not None}
            if not self.receipts:
                self.mem["helper_orders"] = retained | claims
        assign(self, f)
        self.reaction_orders = react(self, f)
        if self.receipts:
            # Nothing is the helper's before the World has accepted it. An order that the script
            # repeated and that was never issued (None) takes nothing away from it either.
            sent = self.bank.sent
            claims = {actor: order for actor, order in claims.items() if sent.get(actor) is order}
            host_labor.propose(self.mem, self.view, claims,
                               [actor for actor, order in sent.items() if order and actor not in claims])

    def unique(self, f, token):
        by_civ = self.catalog.unique.get(civ_name(self.scan.civ), {})
        if token in by_civ:
            return by_civ[token]
        raise ScriptError(f"unknown civilization constant {token}")

    def focus(self, f, which=251):
        return self.seat.players.get(f.sn.get(which, -1))

    @property
    def selected(self):
        return self.objects.get(self.mem.get("selected"))

    def invoke(self, f, row, fact):
        op, *a = row
        handler = _DISPATCH.get((fact, op))
        if handler is None:
            raise ScriptError("unknown operation or unsupported position", kind="missing-handler")
        module, width = handler
        if len(a) != width:
            raise ScriptError(f"expected {width} operands, received {len(a)}")
        return module.execute(self, f, op, a)
