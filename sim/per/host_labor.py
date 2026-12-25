"""Which gatherers the labor helper of one script may direct.

Control follows the command that the World really accepted last, never a proposal and never an
order that merely looks the same. Two facts decide, and both belong to this seat:

- The receipt of the helper's own command. Its ``serial`` says that this was the n-th accepted
  command for the worker, and at which tick. The World writes it while it executes the command.
- ``View.commands``, which shows the same pair for the last accepted command of every own unit.

The helper directs a worker while the two are equal. So it does not matter whether somebody else's
command, even for the same order, was accepted before the helper's or after it: the later one wins.
A refused command has no serial, and an order dropped as redundant before it was issued has no
receipt. Neither changes anything.

Without its receipt a command proves nothing. The helper then gains no worker. It keeps one that it
had only if no command at all was accepted for it since. A receipt that arrives after the next pass
over the workers comes too late and gives nothing back. In doubt a worker stays with whoever
else may have commanded it, and the helper can only take it on again once it is idle.

Everything lives in the script's memory, so scans stay transactional and forks, restarts and
snapshots carry it along:

``helper_orders``   worker -> order of the helper that still stands
``helper_marks``    worker -> serial of that order
``helper_pending``  the last batch, until its receipts arrive

Books without ``gather_access`` never come here. They keep the bookkeeping that their recordings
were made with.
"""
from __future__ import annotations

# Settings beside the task of a unit. Their receipts say nothing about who directs it.
SETTINGS = ("stance", "hold_inside", "rally")


def _serials(view):
    return {uid: (count, tick) for uid, count, tick in view.commands}


def replies(orders, accepted, serials):
    """``{actor: answer}`` for the one task order that a batch may hold per actor.

    The answer is False if refused, else the serial, or True if the receipt has none.
    """
    return {o.actor: ok and (serial or True) for o, ok, serial in zip(orders, accepted, serials, strict=True)
            if o.verb not in SETTINGS and o.verb != "tribute"}


def propose(memory, view, claims, sent=()):
    """Remember a batch before it is issued. ``claims`` are the helper's own orders in it.

    ``sent`` names workers that the script now commands itself. Until a receipt says otherwise
    they are no longer the helper's.
    """
    seen, orders, marks = _serials(view), memory.setdefault("helper_orders", {}), memory.setdefault("helper_marks", {})
    lent = {uid: (orders.pop(uid), marks.pop(uid)) for uid in sent if uid in orders}
    memory["helper_pending"] = dict(tick=view.tick, lent=lent, claims={
        uid: (order, seen.get(uid, (0, 0))[0]) for uid, order in claims.items()})


def settle(memory, tick, answers):
    """Apply the receipts of the batch proposed at ``tick``. A refused order takes and gives nothing."""
    pending = memory.get("helper_pending")
    if pending is None or pending["tick"] != tick:
        return      # too late: refresh() has already judged these workers without them
    del memory["helper_pending"]
    orders, marks = memory["helper_orders"], memory["helper_marks"]
    for uid, (order, mark) in pending["lent"].items():
        if not answers.get(uid):
            orders[uid], marks[uid] = order, mark
    for uid, (order, count) in pending["claims"].items():
        if answer := answers.get(uid):
            orders.pop(uid, None), marks.pop(uid, None)
            # A bare (seat, actor, reason) does not tell the place. It can only stand for the
            # first command since the observation: any other one in between ends the claim.
            serial = (count + 1, tick) if answer is True else answer
            if serial[0] > count:
                orders[uid], marks[uid] = order, serial


def refresh(memory, view):
    """Drop every worker that has another order, or was commanded by anybody else since."""
    orders, marks = memory.setdefault("helper_orders", {}), memory.setdefault("helper_marks", {})
    if pending := memory.pop("helper_pending", None):
        # Never acknowledged, so nothing in it is a claim. Whom the script meant to command stays
        # with the helper only if the serial below shows that no command was accepted.
        for uid, (order, mark) in pending["lent"].items():
            orders[uid], marks[uid] = order, mark
    last, tasks = _serials(view), {u.id: u.order for u in view.own}
    for uid in [uid for uid, order in orders.items()
                if tasks.get(uid) != order or uid not in marks or last.get(uid) != marks[uid]]:
        del orders[uid]
        marks.pop(uid, None)
