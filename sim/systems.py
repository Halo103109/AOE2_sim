"""Optional per-world systems behind one dispatcher.

``World(..., systems=None)`` keeps the original engine. A non-empty mapping such as
``{"endgame": {...}, "exchange": {...}, "relations": {...}, "construction": {...},
"harvest": {...}, "objectives": {...}, "battlefield": {...}}`` attaches one instance of
each named module. Keys are names in :data:`SYSTEMS`; each value is that module's own
JSON configuration (``None`` or ``{}`` selects its defaults). The World only calls the
small surface below, so a controller can extend :data:`SYSTEMS` later without
touching the kernel. See ``sim/systems.md``.
"""
from __future__ import annotations

from copy import deepcopy

from .attack_clock import AttackClock
from .arrival import Arrival
from .auras import Auras
from .battlefield import Battlefield
from .bursts import Bursts
from .projectiles import Projectiles
from .volley import Volleys
from .construction import Construction
from .endgame import Endgame
from .aid import Aid
from .exchange import Exchange, VERBS as EXCHANGE_VERBS
from .harvest import Harvest
from .livestock import Livestock
from .wildlife import Wildlife
from .navigation import Navigation
from .fortifications import Fortifications
from .incoming import Incoming
from .posture import BuildingGuard, Posture, VERBS as POSTURE_VERBS
from .shelter import Shelter, VERBS as SHELTER_VERBS
from .objectives import OBJECTIVE_VERBS, Objectives
from .relations import Relations, VERBS as RELATION_VERBS

SCHEMA = "sim.systems.v1"
RESIGN = "resign"
HEAL = "heal"
CONSTRUCTION_VERBS = frozenset(("repair", "cancel_build", "rally", "cancel_job"))


def _json_dict(name, factory):
    """Inline JSON only: a path, a module name or any other object is refused, never read."""
    def build(config):
        if config is not None and not isinstance(config, dict):
            raise ValueError(f"systems[{name!r}] must be a JSON object or null")
        return factory({} if config is None else config)
    return build


# Settings key -> constructor taking that key's configuration. Order is the call order.
SYSTEMS = {"endgame": Endgame, "exchange": Exchange, "relations": Relations,
           "construction": _json_dict("construction", Construction),
           "harvest": _json_dict("harvest", Harvest.from_settings),
           "livestock": _json_dict("livestock", Livestock),
           "wildlife": _json_dict("wildlife", Wildlife),
           "arrival": _json_dict("arrival", Arrival),
           "navigation": _json_dict("navigation", Navigation),
           "incoming": _json_dict("incoming", Incoming),
           "fortifications": _json_dict("fortifications", Fortifications),
           "posture": _json_dict("posture", Posture),
           "building_guard": _json_dict("building_guard", BuildingGuard),
           "shelter": _json_dict("shelter", Shelter),
           "aid": _json_dict("aid", Aid),
           "objectives": _json_dict("objectives", Objectives),
           "battlefield": _json_dict("battlefield", Battlefield),
           "timing": _json_dict("timing", AttackClock),
           "auras": _json_dict("auras", Auras),
           "projectiles": _json_dict("projectiles", Projectiles),
           "volley": _json_dict("volley", Volleys),
           "bursts": _json_dict("bursts", Bursts)}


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
        modules = {}
        for name in SYSTEMS:
            if name in settings:
                modules[name] = SYSTEMS[name](deepcopy(settings[name]))
            elif name == "endgame" and "objectives" in settings:
                # Control goals must be settled by someone: the default endgame keeps the
                # World's victory mode, and sandbox still never ends early.
                modules[name] = Endgame({})
        self.modules = modules
        self.endgame = self.modules.get("endgame")
        self.exchange = self.modules.get("exchange")
        self.relations = self.modules.get("relations")
        self.aid = self.modules.get("aid")
        if self.aid and not (self.exchange and self.relations):
            raise ValueError("aid requires both exchange and relations")
        self.construction = self.modules.get("construction")
        self.harvest = self.modules.get("harvest")
        self.wildlife = self.modules.get("wildlife")
        if self.wildlife and "livestock" in self.modules:
            raise ValueError("wildlife already includes herds; do not attach livestock as well")
        # Wildlife is livestock with more species. The World talks to one module for both.
        self.livestock = self.wildlife or self.modules.get("livestock")
        self.arrival = self.modules.get("arrival")
        self.navigation = self.modules.get("navigation")
        self.incoming = self.modules.get("incoming")
        self.fortifications = self.modules.get("fortifications")
        self.posture = self.modules.get("posture")
        self.shelter = self.modules.get("shelter")
        self.objectives = self.modules.get("objectives")
        self.battlefield = self.modules.get("battlefield")
        self.timing = self.modules.get("timing")
        self.auras = self.modules.get("auras")
        self.projectiles = self.modules.get("projectiles")
        self.volley = self.modules.get("volley")
        self.bursts = self.modules.get("bursts")
        if self.incoming and self.incoming.reactions and not (self.posture and self.projectiles):
            raise ValueError("incoming reactions require posture and projectiles")
        self.verbs = frozenset((RESIGN,) if self.endgame else ()) | frozenset(
            POSTURE_VERBS if self.posture else ()) | frozenset(
            SHELTER_VERBS if self.shelter else ()) | frozenset(
            EXCHANGE_VERBS if self.exchange else ()) | frozenset(
            RELATION_VERBS if self.relations else ()) | frozenset(
            CONSTRUCTION_VERBS if self.construction else ()) | frozenset(
            OBJECTIVE_VERBS if self.objectives else ()) | frozenset(
            (HEAL,) if self.battlefield else ())
        # Verbs whose units the module moves in World.step instead of combat.plan.
        self.planned = frozenset(("trade",) if self.exchange else ()) | frozenset(
            ("repair",) if self.construction else ()) | frozenset(
            OBJECTIVE_VERBS if self.objectives else ()) | frozenset(
            (HEAL,) if self.battlefield else ())

    def bind(self, w):
        """Rule- and map-dependent checks once the World has its seats. Raises ValueError."""
        if self.harvest:
            self.harvest.bind(w)
        if self.livestock:
            self.livestock.bind(w)
        if self.objectives:
            self.objectives.validate(w)
        for module in (self.auras, self.projectiles, self.volley, self.bursts, self.shelter,
                       self.fortifications):
            if module:
                module.bind(w)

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
        if self.posture and order.verb in POSTURE_VERBS:
            return self.posture.command(w, u, order)
        if self.shelter and order.verb in SHELTER_VERBS:
            return self.shelter.command(w, u, order)
        if self.exchange and order.verb in EXCHANGE_VERBS:
            return self.exchange.command(w, u, order)
        if self.construction and order.verb in CONSTRUCTION_VERBS:
            reason = self.construction.command(w, u, order)
            if not reason and order.verb == "cancel_build" and u.id not in w.units:
                # A cancelled foundation leaves without World.kill (no loss, no death event);
                # the other modules still drop every reference to it.
                type(w).on_removed(w, u)
            return reason
        if self.objectives and order.verb in OBJECTIVE_VERBS:
            return self.objectives.command(w, u, order)
        if self.battlefield and order.verb == HEAL:
            return self.battlefield.command(w, u, order)
        return self.relations.command(w, u, order)

    def replaced(self, w, u, before):
        """Forget superseded autonomous orders and obsolete trade routes."""
        if self.posture:
            self.posture.replaced(u, before)
        if self.bursts:
            self.bursts.replaced(w, u, before)
        if (self.exchange and before.verb == "trade" and u.order != before
                and u.order.verb != "trade" and u.id in self.exchange.routes):
            self.exchange.cancel(w, u)

    def plan(self, w, u, moves):
        verb = u.order.verb
        if verb == "trade":
            self.exchange.plan(w, u, moves)
        elif verb == "repair":
            self.construction.plan(w, u, moves)
        elif verb == HEAL:
            self.battlefield.plan(w, u, moves)
        else:
            self.objectives.plan(w, u, moves)

    def on_removed(self, w, u):
        """Every unit leaving the world, by death, endgame clearing or a cancelled foundation.

        Harvest is not called here: a destroyed field's stock is booked once, where
        ``economy.on_death`` zeroes it."""
        if self.exchange:
            self.exchange.on_death(w, u)
        if self.relations:
            self.relations.on_death(w, u)
        if self.incoming:
            self.incoming.remove(w, u)
        if self.shelter:
            self.shelter.remove(w, u)
        if self.fortifications:
            self.fortifications.paid.discard(u.id)
        if self.construction:
            self.construction.on_death(w, u)
        if self.objectives:
            self.objectives.on_death(w, u)
        if self.posture:
            self.posture.remove(u.id)
        if self.timing:
            self.timing.remove(u.id)
        if self.bursts:
            self.bursts.remove(w, u.id)

    def settle(self, w):
        """Before the outcome: release, harvest decay, objective timers. Once per tick."""
        if self.posture:
            self.posture.settle(w)
        if self.incoming and self.incoming.reactions:
            self.incoming.settle(w)
        if self.shelter:
            self.shelter.settle(w)
        if self.harvest:
            self.harvest.finish(w)
        if self.livestock:
            self.livestock.finish(w)
        if self.objectives:
            w.goal_sides = frozenset(self.objectives.finish(w))

    def finish(self, w):
        """Relation commits follow deaths and elimination, before the next frame's sight.
        Objective memories are refreshed last, so observing the world never changes it."""
        if self.relations and w.outcome is None:
            self.relations.finish(w)
        if self.objectives:
            self.objectives.sync(w)
        if self.bursts:
            self.bursts.close(w)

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
        sources = ()
        if self.harvest:
            # Seat-local handles of nodes this seat has seen; never referee IDs or unseen nodes.
            sources = tuple(sorted(self.harvest.observed_sources(w, owner).items(), reverse=True))
        relations = self.relations.public(w, owner) if self.relations else None
        if self.aid:
            relations = self.aid.public(relations, w.players[owner], owner, self.exchange)
        return dict(partners=partners, vision=self.vision(w, owner), relations=relations,
                    quotes=quotes, routes=routes,
                    resign_pending=bool(self.endgame and owner in self.endgame.pending),
                    modules=tuple(self.modules),
                    objectives=self.objectives.observe(w, owner) if self.objectives else None,
                    harvest_sources=sources)

    def audit(self, w):
        if self.exchange:
            self.exchange.check(w)
        if self.aid:
            self.aid.audit(w, self.exchange)
        if self.harvest:
            self.harvest.audit(w)
        if self.shelter:
            self.shelter.audit(w)
        if self.livestock:
            self.livestock.audit(w)

    def state(self):
        """Configuration and complete module state, all JSON. Part of World.checksum."""
        return dict(schema=SCHEMA, settings=deepcopy(self.settings),
                    state={name: module.state() for name, module in self.modules.items()})

    def report(self, w):
        out = {}
        if self.arrival:
            out["arrival"] = self.arrival.state()
        if self.wildlife:
            out["wildlife"] = self.wildlife.report(w)
        if self.endgame:
            out["endgame"] = self.endgame.standings(w)
        if self.exchange:
            state = self.exchange.state()
            out["exchange"] = {k: state[k] for k in ("prices", "metrics", "counts")}
        if self.relations:
            state = self.relations.state()
            out["relations"] = {k: state[k] for k in ("pacts", "offers")}
        return out
