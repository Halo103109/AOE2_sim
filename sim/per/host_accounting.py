"""Reconcile speculative script spending with the seat's own order receipts.

An accepted purchase uses the scan's quote. No hidden refusal details are
kept. Do not rerun the script, reread a goal, infer income from a rejection,
or turn a worker walking to a site into a paid foundation.
"""
from ..session.orders import Receipt
from .register_ops import math32


def debit(resource, amount):
    return tuple(amount if i == resource else 0 for i in range(4))


class Journal:
    def __init__(self, escrow):
        self.opening = tuple(escrow)
        self.events = []

    def purchase(self, order, cost, cap=None):
        # Use object identity until the simultaneous batch is finalized.
        # Identical tribute orders are distinct transactions.
        self.events.append(("pay", order, tuple(cost), None if cap is None else tuple(cap)))

    def change(self, index, operation, operand, balance):
        self.events.append(("change", index, operation, operand, balance))

    def bind(self, orders):
        if self.events:
            positions = {id(order): i for i, order in enumerate(orders)}
            self.events = [(tag, positions.get(id(key)) if tag == "pay" else key, *args)
                           for tag, key, *args in self.events]
        return self

    def settle(self, memory, accepted):
        # Fold only accounting operations in their original order. Observed
        # command operands are already resolved. Later releases must still win.
        refund = [0] * 4
        escrow = list(self.opening)
        for event in self.events:
            if event[0] == "pay":
                _, idx, cost, cap = event
                if idx is None or not accepted[idx]:
                    refund = [a+b for a, b in zip(refund, cost)]
                elif cap is not None:
                    escrow = [min(e, b+r) for e, b, r in zip(escrow, cap, refund)]
            else:
                _, i, op, value, limit = event
                escrow[i] = max(0, min(limit+refund[i], math32(escrow[i], op, value)))
        if any(refund):
            memory["remaining"] = tuple(v+r for v, r in zip(memory["remaining"], refund))
            memory["escrow"][:] = [min(e, v) for e, v in zip(escrow, memory["remaining"])]


def serials(tick, receipts):
    """Where the World carried each command out, see ``model.Row``. None if a row does not tell.

    A command for an observation is never executed before it, so an older row answers another batch.
    """
    found = [getattr(row, "serial", None) for row in receipts]
    if any(serial is not None and serial[1] < tick for serial in found):
        raise ValueError("stale command receipt")
    return found


def decisions(owner, orders, receipts):
    """Accept seat-local Session receipts or a single seat's World.issue rows."""
    flags = []
    for order, response in zip(orders, receipts, strict=True):
        if isinstance(response, Receipt):
            valid = (response.actor == order.actor and response.verb == order.verb
                     and type(response.actor) is int and type(response.accepted) is bool
                     and type(response.reason) is str and response.accepted == (response.reason == ""))
            accepted = response.accepted
        else:
            if not isinstance(response, (tuple, list)) or len(response) != 3:
                raise ValueError("invalid command receipt")
            player, actor, reason = response
            valid = (type(player) is int and player == owner and type(actor) is int
                     and actor == order.actor and type(reason) is str)
            accepted = reason == ""
        if not valid:
            raise ValueError("unmatched command receipt")
        flags.append(accepted)
    return flags
