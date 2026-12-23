"""Seat-local PER diplomacy, resource receipts and explicit fair-play limits."""
from ..aid import AidView, quote
from ..model import Tribute
from .host_catalog import RES, STOCK
from .host_accounting import debit
from .language import ScriptError


class Diplomacy:
    facts = {"players-tribute": 4, "players-tribute-memory": 4}
    actions = {"tribute-to-player": 3, "up-tribute-to-player": 4,
               "clear-tribute-memory": 2, "set-stance": 2, "up-get-player-color": 2,
               "up-cc-add-resource": 4, "fe-break-point": 4}

    @staticmethod
    def aid_resource(code):
        if code not in range(4):
            raise ScriptError(f"invalid tribute resource {code}")
        return STOCK[code]

    def tribute_value(self, f, peer, code, memory):
        index = self.aid_resource(code)
        info = getattr(self.view, "relations", None)
        if not isinstance(info, AidView):
            f.approximate("aid:no-receipt-ledger")
            return 0
        received = dict(info.received).get(peer, (0, 0, 0, 0))[index]
        if memory:
            received -= self.mem.get("tribute_clear", {}).get((peer, code), 0)
        return received

    def tribute(self, f, peer, code, amount):
        index = self.aid_resource(code)
        b, info = self.bank, getattr(self.view, "relations", None)
        if not isinstance(info, AidView):
            f.approximate("aid:no-receipt-ledger")
            reason = "aid_disabled"
        elif peer == self.view.owner or peer not in self.scan.active:
            reason = "invalid_peer"
        elif peer not in self.view.partners:
            f.approximate("aid:partners-only")
            reason = "not_partner"
        elif amount <= 0:
            reason = "nonpositive_amount"
        else:
            market = next((u for u in self.view.own if u.kind == info.market
                           and u.finished and not u.inside), None)
            net, fee = quote(amount, self.free()[index], info.tax)
            if not market:
                reason = "no_market"
            elif not net:
                reason = "insufficient_resources"
            else:
                # Send only what this scan could reserve. Credits arriving
                # during another seat's turn cannot enlarge this transaction.
                b.budget[index] -= net + fee
                self.transfers.append(Tribute(market.id, "tribute", peer, item=RES[code], amount=net))
                self.journal.purchase(self.transfers[-1], debit(index, net + fee))
                f.event("tribute", peer=self.seat.ids[peer], resource=code, amount=net, fee=fee)
                return
        b.failures.append(("tribute", RES[code], reason))

    def propose(self, f, peer, stance):
        """The simulator settles bilateral offers at tick end. Never rewrite fixed teams."""
        if stance not in (0, 1, 3):
            raise ScriptError(f"unknown stance {stance}")
        if peer == self.view.owner or peer not in self.scan.active or self.stance(peer) == stance:
            return
        b, r = self.bank, getattr(self.view, "relations", None)
        if r is None or r.locked_teams:
            reason = "teams_locked"
        elif peer in self.view.partners and peer not in r.alliances:
            reason = "fixed_team"
        else:
            f.approximate("diplomacy:bilateral-pacts")
            incoming = {p: kind for p, kind, _ in r.incoming}
            outgoing = {p: kind for p, kind, _ in r.outgoing}
            if peer in r.alliances:
                verb = "break_alliance"
            elif peer in dict(r.truces):
                verb = "break_truce"
            elif stance == 3:
                return
            else:
                kind = "alliance" if stance == 0 else "truce"
                if incoming.get(peer) == kind:
                    verb = "accept_" + kind
                elif outgoing.get(peer) == kind:
                    return
                else:
                    verb = "withdraw_offer" if peer in outgoing else "offer_" + kind
            actor = next((u for u in self.view.own if u.finished and not u.inside
                          and u.id not in b.sent), None)
            if actor and b.send(actor, verb, peer):
                f.event("diplomacy", peer=self.seat.ids[peer], verb=verb)
                return
            reason = "no_available_actor"
        b.failures.append(("set-stance", str(self.seat.ids[peer]), reason))

    def execute(self, f, op, a):
        if op == "up-cc-add-resource":
            # No administrative minting in a fair-play match, even when the
            # source script would permit it without in-game cheats enabled.
            code, amount = f.value(*a[:2]), f.value(*a[2:])
            f.approximate("fair-play:cheat-denied")
            self.bank.failures.append((op, str(code), "cheat_denied"))
            f.event("denied", resource=code, amount=amount)
            return
        if op == "fe-break-point":
            goal = f.num(a[3])
            if f.test(f.num(a[0]), *a[1:3]) and (goal == -1 or f.get(goal) >= 1):
                f.event("diagnostic", kind=op)
            return
        who, code = f.num(a[0]), f.num(a[1])
        if op in Diplomacy.facts:
            return self.owners(f, who, lambda peer: f.test(
                self.tribute_value(f, peer, code, op.endswith("-memory")), *a[2:]))
        peers = self.players(f, who)
        if op == "up-get-player-color":
            f.approximate("player:script-number-as-color")
            color = self.seat.ids[peers[0]] if len(peers) == 1 else -1
            f.put(f.key(a[1]), color if color in range(1, 9) else -1)
            self.mem["text"] = f"Player {color}" if color in range(1, 9) else ""
        elif op == "clear-tribute-memory":
            for peer in peers:
                value = self.tribute_value(f, peer, code, False)
                self.mem.setdefault("tribute_clear", {})[peer, code] = value
        elif op == "set-stance":
            for peer in peers:
                self.propose(f, peer, code)
        else:
            amount = f.num(a[2]) if len(a) == 3 else f.value(*a[2:])
            if not peers:
                self.bank.failures.append(("tribute", str(code), "invalid_peer"))
            for peer in peers:
                self.tribute(f, peer, code, amount)
