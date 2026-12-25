"""Which gatherers the labor helper of one script may direct.

Control follows the command that the World really accepted last, never a proposal and never an
order that merely looks the same. Two facts decide, and both belong to this seat: the receipts of
the helper's own batch, and ``View.commands``, which counts the accepted commands of every own unit.
So a repeat of the same order by the script or by another caller takes the worker over, while an
order that was dropped as redundant before it was issued has no receipt and changes nothing.

Everything lives in the script's memory, so scans stay transactional and forks, restarts and
snapshots carry it along:

``helper_orders``   worker -> order of the helper that still stands
``helper_marks``    worker -> its command count right after that order
``helper_pending``  the last batch, until its receipts arrive

Books without ``gather_access`` never come here. They keep the bookkeeping that their recordings
were made with.
"""
from __future__ import annotations

# Settings beside the task of a unit. Their receipts say nothing about who directs it.
SETTINGS = ("stance", "hold_inside", "rally")


def _counts(view):
    return {uid: (count, tick) for uid, count, tick in view.commands}


def replies(orders, accepted):
    """``{actor: accepted}`` for the one task order that a batch may hold per actor."""
    return {o.actor: ok for o, ok in zip(orders, accepted, strict=True)
            if o.verb not in SETTINGS and o.verb != "tribute"}


def propose(memory, view, claims, sent=()):
    """Remember a batch before it is issued. ``claims`` are the helper's own orders in it.

    ``sent`` names helper workers that the script now commands itself. Until a receipt says
    otherwise they are no longer the helper's.
    """
    counts, orders, marks = _counts(view), memory.setdefault("helper_orders", {}), memory.setdefault("helper_marks", {})
    lent = {uid: (orders.pop(uid), marks.pop(uid)) for uid in sent if uid in orders}
    memory["helper_pending"] = dict(
        tick=view.tick, lent=lent,
        claims={uid: (order, counts.get(uid, (0, 0))[0]) for uid, order in claims.items()})


def settle(memory, answers):
    """Apply receipts. A refused order takes and gives nothing."""
    pending = memory.pop("helper_pending", None)
    if pending is None:
        return
    orders, marks = memory["helper_orders"], memory["helper_marks"]
    for uid, (order, count) in pending["claims"].items():
        if answers.get(uid):
            orders[uid], marks[uid] = order, count + 1
    for uid, (order, count) in pending["lent"].items():
        if not answers.get(uid):
            orders[uid], marks[uid] = order, count


def refresh(memory, view):
    """Drop every worker that has another order, or was commanded by anybody else since."""
    orders, marks = memory.setdefault("helper_orders", {}), memory.setdefault("helper_marks", {})
    counts, tasks = _counts(view), {u.id: u.order for u in view.own}
    if pending := memory.get("helper_pending"):
        # No receipts were passed on. The same facts can be read off the units themselves.
        now = {uid: counts.get(uid, (0, 0)) for part in ("claims", "lent") for uid in pending[part]}
        moved = {uid for part in ("claims", "lent") for uid, (_, count) in pending[part].items()
                 if now[uid][0] != count}
        if moved or view.tick > pending["tick"]:
            settle(memory, {uid: uid in pending["lent"] or tasks.get(uid) == pending["claims"][uid][0]
                            and now[uid] == (pending["claims"][uid][1] + 1, pending["tick"])
                            for uid in moved})
    for uid in [uid for uid, order in orders.items()
                if tasks.get(uid) != order or counts.get(uid, (0, 0))[0] != marks.get(uid)]:
        del orders[uid]
        marks.pop(uid, None)
