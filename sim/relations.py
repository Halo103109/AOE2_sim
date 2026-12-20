"""Atomic bilateral diplomacy, shared sight sources and owner-controlled gates."""
from __future__ import annotations

from dataclasses import dataclass

from .model import Order
from .rules import number


DIPLOMACY = frozenset(("offer_alliance", "accept_alliance", "break_alliance",
                       "offer_truce", "accept_truce", "break_truce",
                       "withdraw_offer", "decline_offer"))
GATES = frozenset(("gate_lock", "gate_unlock", "gate_allow", "gate_revoke"))
VERBS = DIPLOMACY | GATES


@dataclass(frozen=True, slots=True)
class RelationView:
    """A single player's private invitations and gate permissions. Times are absolute ticks."""
    locked_teams: bool = True
    vision: tuple[int, ...] = ()
    alliances: tuple[int, ...] = ()
    truces: tuple[tuple[int, int], ...] = ()
    incoming: tuple[tuple[int, str, int], ...] = ()
    outgoing: tuple[tuple[int, str, int], ...] = ()
    gates: tuple[tuple[int, bool, tuple[int, ...]], ...] = ()


def _pair(a, b):
    return (a, b) if a < b else (b, a)


def _active(w, owner):
    return type(owner) is int and owner in w.players and not w.players[owner].defeated


def _cease_fire(w, a, b):
    """Drop direct attacks, pursuit and unfinished windups. Already released shots still fly."""
    for u in w.units.values():
        if u.owner not in (a, b):
            continue
        peer = b if u.owner == a else a

        def matches(key):
            known = w.players[u.owner].memory.get(key) or w.units.get(key)
            return known is not None and known.owner == peer

        if u.order.verb == "attack" and matches(u.order.target):
            u.assign(Order(u.id, "guard" if w.spec(u).footprint else "idle"))
        elif matches(u.focus) or matches(u.aiming):
            u.aiming = u.focus = u.windup = 0
            u.last_target = None
            if u.order.verb in ("assault", "guard"):
                u.path.clear()
                u.path_goal = ()


class Relations:
    """One instance per world. Team membership and victory sides always come from Slot."""
    verbs = VERBS

    def __init__(self, config=None):
        cfg = {} if config is None else config
        if not isinstance(cfg, dict) or set(cfg) - {
            "locked_teams", "shared_vision", "offer_s", "truce_s", "gates"
        }:
            raise ValueError("unknown relations setting")
        self.locked_teams = cfg.get("locked_teams", True)
        self.shared_vision = cfg.get("shared_vision", False)
        if type(self.locked_teams) is not bool or type(self.shared_vision) is not bool:
            raise ValueError("locked_teams and shared_vision must be boolean")
        self.offer_s = number(cfg.get("offer_s", 30), .000001)
        self.truce_s = number(cfg.get("truce_s", 60), .000001)
        names = cfg.get("gates", ["gate"])
        if (not isinstance(names, (list, tuple)) or
                not all(type(v) is str and v.strip() for v in names) or len(set(names)) != len(names)):
            raise ValueError("gates must list distinct building names")
        self.gates = frozenset(names)
        # Offers have direction. Treaties have a single entry shared by both participants.
        self._offers = {}    # (from, to) -> (kind, expires)
        self._pacts = {}     # sorted pair -> (kind, expires or 0)
        self._locked = set()
        self._access = {}    # gate -> set of explicitly allowed allies
        self._pending = {}   # (from, to) -> (actor, verb)
        self._controls = {}  # gate -> (owner, verb, target)

    def allied(self, w, a, b):
        """Combat protection. This includes a truce but does not confer economic privileges."""
        return w.players[a].slot.side == w.players[b].slot.side or _pair(a, b) in self._pacts

    def partner(self, w, a, b):
        """Direct, full partner. Neither a truce nor an ally's ally qualifies."""
        return (w.players[a].slot.side == w.players[b].slot.side or
                self._pacts.get(_pair(a, b), (None,))[0] == "alliance")

    def vision(self, w, owner):
        if type(owner) is not int or owner not in w.players:
            raise ValueError("unknown player")
        if not self.shared_vision or w.players[owner].defeated:
            return (owner,)
        return tuple(k for k in sorted(w.players) if _active(w, k) and self.partner(w, owner, k))

    def _gate(self, w, u):
        return bool(type(getattr(u, "id", None)) is int and w.units.get(u.id) is u
                    and u.kind in self.gates and u.hp > 0
                    and not u.builders_needed and w.spec(u).footprint and u.kind not in w.rules.supplies)

    def passable(self, w, owner, host):
        """Check one physical gate, not arbitrary walkable structures such as farms."""
        u = w.units.get(host) if type(host) is int else host
        if (not _active(w, owner) or not self._gate(w, u) or not _active(w, u.owner)
                or u.id in self._locked):
            return False
        return owner == u.owner or (owner in self._access.get(u.id, ())
                                    and self.partner(w, owner, u.owner))

    def public(self, w, owner):
        """Never return another player's invitations, object IDs or private access lists."""
        vision = self.vision(w, owner)
        allies, truces, incoming, outgoing, gates = [], [], [], [], []
        for k in sorted(w.players):
            pact = self._pacts.get(_pair(owner, k))
            if pact:
                if pact[0] == "alliance":
                    allies.append(k)
                else:
                    truces.append((k, pact[1]))
            if (k, owner) in self._offers:
                incoming.append((k, *self._offers[k, owner]))
            if (owner, k) in self._offers:
                outgoing.append((k, *self._offers[owner, k]))
        for u in w.units.values():
            if u.owner == owner and self._gate(w, u):
                gates.append((u.id, u.id in self._locked, tuple(sorted(self._access.get(u.id, ())))))
        return RelationView(self.locked_teams, vision, tuple(allies), tuple(truces),
                            tuple(incoming), tuple(outgoing), tuple(sorted(gates)))

    def command(self, w, u, order):
        """Check the pre-tick relation. No proposal, access, or targeting changes until finish."""
        verb, target = order.verb, order.target
        if type(verb) is not str or verb not in VERBS:
            return "unknown"
        if (type(getattr(u, "id", None)) is not int or w.units.get(u.id) is not u
                or type(order.actor) is not int or order.actor != u.id
                or not _active(w, u.owner) or u.hp <= 0 or u.inside or u.builders_needed):
            return "unavailable"
        if order.point is not None or order.item != "" or type(target) is not int:
            return "invalid_relation_order"
        a, b = u.owner, target
        if verb in GATES:
            if not self._gate(w, u):
                return "not_a_gate"
            if u.id in self._controls:
                return "gate_pending"
            if verb in ("gate_lock", "gate_unlock"):
                if b != 0:
                    return "invalid_relation_order"
                if (verb == "gate_lock") == (u.id in self._locked):
                    return "unchanged_gate"
            else:
                if not _active(w, b) or b == a or not self.partner(w, a, b):
                    return "not_partner"
                if (verb == "gate_allow") == (b in self._access.get(u.id, ())):
                    return "unchanged_gate"
            self._controls[u.id] = (a, verb, b)
            return ""
        if self.locked_teams:
            return "teams_locked"
        if not _active(w, b) or a == b:
            return "invalid_peer"
        if w.players[a].slot.side == w.players[b].slot.side:
            return "fixed_team"
        if (a, b) in self._pending:
            return "relation_pending"
        pact = self._pacts.get(_pair(a, b))
        action, name = verb.split("_", 1)
        if action == "break":
            if not pact or pact[0] != name:
                return "no_pact"
        elif pact:
            return "already_paired"
        elif action == "offer":
            if (a, b) in self._offers:
                return "offer_exists"
        elif action == "accept":
            if self._offers.get((b, a), (None,))[0] != name:
                return "no_offer"
        elif ((b, a) if action == "decline" else (a, b)) not in self._offers:
            return "no_offer"
        self._pending[a, b] = (u.id, verb)
        return ""

    def on_death(self, w, u):
        """A dead issuer cannot commit a queued action. Existing treaties belong to seats."""
        self._locked.discard(u.id)
        self._access.pop(u.id, None)
        self._controls.pop(u.id, None)
        for key, (actor, _) in tuple(self._pending.items()):
            if actor == u.id:
                del self._pending[key]

    def _end_offer(self, w, key, why):
        offer = self._offers.pop(key, None)
        if offer:
            w.event("offer_ended", 0, owner=key[0], peer=key[1], pact=offer[0], reason=why)

    def _diplomacy(self, w):
        # Both seats saw the previous frame. Withdrawal wins a simultaneous acceptance.
        accepted, breaks, proposals = {}, set(), []
        for (a, b), (actor, verb) in sorted(self._pending.items()):
            if not (_active(w, a) and _active(w, b)) or actor not in w.units:
                continue
            action, name = verb.split("_", 1)
            if action == "offer":
                proposals.append((a, b, name))
            elif action == "break":
                breaks.add(_pair(a, b))
            elif action == "accept":
                accepted.setdefault(_pair(a, b), []).append((b, a))
            else:
                self._end_offer(w, (b, a) if action == "decline" else (a, b), action)
        self._pending.clear()
        for pair, (kind, end) in sorted(self._pacts.items()):
            alive = all(_active(w, k) for k in pair)
            if not alive or pair in breaks or (end and end <= w.tick):
                del self._pacts[pair]
                why = "defeated" if not alive else "break" if pair in breaks else "expired"
                w.event("pact_ended", 0, owner=pair[0], peer=pair[1], pact=kind, reason=why)
                w._dirty = True
        for (a, b), sources in sorted(accepted.items()):
            choices = {self._offers[key][0] for key in sources if key in self._offers}
            if not choices:
                continue
            # Crossed acceptances of unlike terms are ambiguous. Require new consent.
            why = "agreement" if len(choices) == 1 else "conflict"
            self._end_offer(w, (a, b), why)
            self._end_offer(w, (b, a), why)
            if len(choices) == 1:
                name = choices.pop()
                end = w.tick + max(1, w.ticks(self.truce_s)) if name == "truce" else 0
                self._pacts[a, b] = (name, end)
                _cease_fire(w, a, b)
                w._dirty = True
                w.event("pact_began", 0, owner=a, peer=b, pact=name, until=end)
        for key, (_, end) in sorted(self._offers.items()):
            if not all(_active(w, k) for k in key):
                self._end_offer(w, key, "defeated")
            elif end <= w.tick:
                self._end_offer(w, key, "expired")
        for a, b, name in proposals:
            if _pair(a, b) not in self._pacts:
                end = w.tick + max(1, w.ticks(self.offer_s))
                self._offers[a, b] = (name, end)
                w.event("offered", 0, owner=a, peer=b, pact=name, until=end)

    def finish(self, w):
        """Commit at the end of a tick, after deaths and seat elimination, before next sight."""
        if self._pending or self._offers or self._pacts:
            self._diplomacy(w)
        for key, (a, verb, b) in sorted(self._controls.items()):
            gate = w.units.get(key)
            if not self._gate(w, gate) or gate.owner != a or not _active(w, a):
                continue
            if verb == "gate_lock":
                self._locked.add(key)
            elif verb == "gate_unlock":
                self._locked.discard(key)
            elif verb == "gate_allow":
                if not (_active(w, b) and self.partner(w, a, b)):
                    continue
                self._access.setdefault(key, set()).add(b)
            else:
                self._access.get(key, set()).discard(b)
            w.event("gate_control", key, owner=a, verb=verb, peer=b)
            w._dirty = True
        self._controls.clear()
        # A new alliance must never resurrect permissions from a previous one.
        for key, rights in sorted(self._access.items()):
            gate = w.units.get(key)
            keep = {k for k in rights if gate and _active(w, gate.owner) and _active(w, k)
                    and self.partner(w, gate.owner, k)}
            if keep != rights:
                w._dirty = True
            if keep:
                self._access[key] = keep
            else:
                del self._access[key]

    def state(self):
        """Independent, canonical JSON including uncommitted intents. Referee use only."""
        return dict(locked_teams=self.locked_teams, shared_vision=self.shared_vision,
                    offer_s=self.offer_s, truce_s=self.truce_s, gates=sorted(self.gates),
                    offers=[[*key, *v] for key, v in sorted(self._offers.items())],
                    pacts=[[*key, *v] for key, v in sorted(self._pacts.items())],
                    locked=sorted(self._locked),
                    access=[[k, sorted(v)] for k, v in sorted(self._access.items())],
                    pending=[[*key, *v] for key, v in sorted(self._pending.items())],
                    controls=[[k, *v] for k, v in sorted(self._controls.items())])
