"""Optional per-world systems: endgame, exchange and relations behind one dispatcher.

``World(..., systems=None)`` keeps the original engine. A non-empty mapping such as
``{"endgame": {...}, "exchange": {...}, "relations": {...}}`` attaches one instance of
each named module. Keys are names in :data:`SYSTEMS`; each value is that module's own
JSON configuration (``None`` or ``{}`` selects its defaults). The World only calls the
small surface below, so a controller can extend :data:`SYSTEMS` later without
touching the kernel. See ``sim/systems.md``.
"""
from __future__ import annotations

from copy import deepcopy

from .endgame import Endgame
from .exchange import Exchange, VERBS as EXCHANGE_VERBS
from .relations import Relations, VERBS as RELATION_VERBS

SCHEMA = "sim.systems.v1"
RESIGN = "resign"
# Settings key -> constructor taking that key's configuration. Order is the call order.
SYSTEMS = {"endgame": Endgame, "exchange": Exchange, "relations": Relations}


def enabled(settings):
    """Absent or empty settings select the original engine, byte for byte."""
    if settings is None:
        return False
    if not isinstance(settings, dict):
        raise ValueError("systems must be a mapping of module names to configurations")
    return bool(settings)


class Systems:
    """The modules attached to one world. Plain data, copied with the world."""

    def __init__(self, settings):
        if not enabled(settings):
            raise ValueError("systems needs at least one module")
        unknown = set(settings) - set(SYSTEMS)
        if unknown or not all(isinstance(k, str) for k in settings):
            raise ValueError(f"unknown systems: {sorted(map(str, unknown))}")
        self.settings = deepcopy(settings)
        self.modules = {name: SYSTEMS[name](deepcopy(settings[name]))
                        for name in SYSTEMS if name in settings}
        self.endgame = self.modules.get("endgame")
        self.exchange = self.modules.get("exchange")
        self.relations = self.modules.get("relations")
        self.verbs = frozenset((RESIGN,) if self.endgame else ()) | frozenset(
            EXCHANGE_VERBS if self.exchange else ()) | frozenset(
            RELATION_VERBS if self.relations else ())

    @classmethod
    def create(cls, settings):
        return cls(settings) if enabled(settings) else None

    # ----- construction -------------------------------------------------------------
    def victory(self, default):
        """The single victory mode: the endgame's explicit choice, else the World argument."""
        chosen = self.endgame.config["victory"] if self.endgame else None
        return chosen or default

    def limit_s(self, default):
        """The single time limit: the endgame's ``time.limit_s``, else the World argument."""
        chosen = self.endgame.config["time"]["limit_s"] if self.endgame else None
        return default if chosen is None else chosen

    # ----- relations ----------------------------------------------------------------
    def allied(self, w, a, b):
        return self.relations.allied(w, a, b)

    def partner(self, w, a, b):
        return self.relations.partner(w, a, b)

    def vision(self, w, owner):
        """Seats whose sight ``owner`` uses: itself plus direct partners when shared."""
        return self.relations.vision(w, owner) if self.relations else (owner,)

    # ----- commands -----------------------------------------------------------------
    def command(self, w, u, order):
        """Reason string for a module verb. ``u`` already belongs to the issuing seat."""
        if order.verb == RESIGN:
            # Only the seat's own unit may carry the request, and only for that seat.
            if order.target not in (0, u.owner) or order.point is not None or order.item:
                return "not_own_seat"
            return self.endgame.resign(w, u.owner)
        if self.exchange and order.verb in EXCHANGE_VERBS:
            return self.exchange.command(w, u, order)
        return self.relations.command(w, u, order)

    def replaced(self, w, u, before):
        """Another accepted command took over a trader: forfeit its route."""
        if (self.exchange and before.verb == "trade" and u.order != before
                and u.order.verb != "trade" and u.id in self.exchange.routes):
            self.exchange.cancel(w, u)

    def plan(self, w, u, moves):
        self.exchange.plan(w, u, moves)

    def on_removed(self, w, u):
        """Every unit leaving the world, by death or by endgame clearing."""
        if self.exchange:
            self.exchange.on_death(w, u)
        if self.relations:
            self.relations.on_death(w, u)

    def finish(self, w):
        """Relation commits follow deaths and elimination, before the next frame's sight."""
        if self.relations and w.outcome is None:
            self.relations.finish(w)

    # ----- views and records --------------------------------------------------------
    def view(self, w, owner):
        """Fields only this seat may see. No foreign referee IDs or other seats' offers."""
        routes = ()
        quotes = ()
        if self.exchange:
            quotes = self.exchange.quotes()
            routes = tuple((uid, r["handle"], r["phase"], r["cargo"])
                           for uid, r in sorted(self.exchange.routes.items())
                           if r["owner"] == owner)
        partners = tuple(k for k in w.players if w.partner(owner, k))
        return dict(partners=partners, vision=self.vision(w, owner),
                    relations=self.relations.public(w, owner) if self.relations else None,
                    quotes=quotes, routes=routes,
                    resign_pending=bool(self.endgame and owner in self.endgame.pending))

    def audit(self, w):
        if self.exchange:
            self.exchange.check(w)

    def state(self):
        """Configuration and complete module state, all JSON. Part of World.checksum."""
        return dict(schema=SCHEMA, settings=deepcopy(self.settings),
                    state={name: module.state() for name, module in self.modules.items()})

    def report(self, w):
        out = {}
        if self.endgame:
            out["endgame"] = self.endgame.standings(w)
        if self.exchange:
            state = self.exchange.state()
            out["exchange"] = {k: state[k] for k in ("prices", "metrics", "counts")}
        if self.relations:
            state = self.relations.state()
            out["relations"] = {k: state[k] for k in ("pacts", "offers")}
        return out
