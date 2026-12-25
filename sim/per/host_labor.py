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

``move_pending``    the last scan's direct worker move orders, until their receipts arrive
``move_watch``      worker -> (pos, point, serial, evidence) of accepted direct moves being checked
``stalled_moves``   worker -> (pos, {point: evidence}, serial) of accepted direct moves proven to
                    complete back to idle with zero displacement from ``pos``; each proof binds
                    current visible resource/node identity, blocking class, layer and era/tech
                    context and is re-verified against the current public View before yielding

Books without ``gather_access`` keep their old ``helper_orders`` bookkeeping under
``auto_gather=True/False``. ``auto_gather="shares"`` always uses receipt/serial ownership, even on
books without ``gather_access``, without forcing reachability filtering on those books.
"""
from __future__ import annotations

from math import hypot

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


def propose_moves(memory, view, moves):
    """Record direct script move orders for gatherers before they are issued.

    ``moves`` maps ``uid -> (pos, point, evidence)``. Leaving ``memory`` untouched when empty keeps
    all existing snapshots and digests identical whenever no direct worker move occurs.
    """
    if not moves:
        memory.pop("move_pending", None)
        return
    seen = _serials(view)
    memory["move_pending"] = dict(
        tick=view.tick,
        moves={uid: (pos, point, seen.get(uid, (0, 0))[0], evidence)
               for uid, (pos, point, evidence) in moves.items()},
    )


def settle_moves(memory, tick, answers):
    """Watch only direct worker moves that the World genuinely accepted at ``tick``."""
    pending = memory.pop("move_pending", None)
    if not isinstance(pending, dict) or pending.get("tick") != tick:
        return
    watch = memory.get("move_watch")
    for uid, entry in pending.get("moves", {}).items():
        if not (isinstance(entry, tuple) and len(entry) == 4):
            continue
        pos, point, count, evidence = entry
        if answer := answers.get(uid):
            serial = (count + 1, tick) if answer is True else answer
            if serial[0] > count:
                if watch is None:
                    watch = memory["move_watch"] = {}
                watch[uid] = (pos, point, serial, evidence)


def refresh_moves(memory, view):
    """Promote accepted direct worker moves that returned to idle with zero displacement.

    Run after ``refresh()`` (when receipts are active), so ``helper_orders`` already reflects
    only workers still owned by the helper. Any displacement, intervening non-helper command,
    or legacy/unrecognized record shape clears the record safely.
    """
    # Unacknowledged moves prove nothing.
    memory.pop("move_pending", None)
    stalled = memory.get("stalled_moves")
    watch = memory.get("move_watch")
    if not stalled and not watch:
        return
    own = {u.id: u for u in view.own}
    seen = _serials(view)
    helper_orders = memory.get("helper_orders", {})
    if stalled:
        if not isinstance(stalled, dict):
            memory.pop("stalled_moves", None)
        else:
            for uid, entry in list(stalled.items()):
                if not (isinstance(entry, tuple) and len(entry) == 3 and isinstance(entry[1], dict)):
                    del stalled[uid]
                    continue
                pos, _, serial = entry
                u = own.get(uid)
                if (u is None or u.inside or not u.finished
                        or hypot(u.pos[0] - pos[0], u.pos[1] - pos[1]) > 1e-6):
                    del stalled[uid]
                    continue
                # Keep proof only while idle at the same accepted serial, or while still on the
                # helper's own gather assignment at the same tile (e.g. harvesting an adjacent node).
                if u.order.verb == "idle":
                    if seen.get(uid) != serial:
                        del stalled[uid]
                elif u.order != helper_orders.get(uid):
                    del stalled[uid]
            if not stalled:
                memory.pop("stalled_moves", None)
    if not watch:
        return
    if not isinstance(watch, dict):
        memory.pop("move_watch", None)
        return
    for uid, entry in list(watch.items()):
        if not (isinstance(entry, tuple) and len(entry) == 4):
            del watch[uid]
            continue
        pos, point, serial, evidence = entry
        u = own.get(uid)
        if u is None or u.inside or not u.finished or seen.get(uid) != serial:
            del watch[uid]
            continue
        if view.tick <= serial[1]:
            continue
        if hypot(u.pos[0] - pos[0], u.pos[1] - pos[1]) > 1e-6:
            # Real movement happened: this order already made progress and is never zero-progress.
            stalled = memory.get("stalled_moves")
            if stalled and uid in stalled:
                del stalled[uid]
                if not stalled:
                    memory.pop("stalled_moves", None)
            del watch[uid]
        elif u.order.verb == "idle":
            # World accepted this move, no later command intervened, at least one tick passed,
            # displacement was zero, and World already returned the worker to idle.
            del watch[uid]
            stalled = memory.setdefault("stalled_moves", {})
            old = stalled.get(uid)
            proofs = (dict(old[1]) if old and isinstance(old, tuple) and len(old) == 3
                      and isinstance(old[1], dict) and hypot(old[0][0] - u.pos[0], old[0][1] - u.pos[1]) <= 1e-6
                      else {})
            proofs[point] = evidence
            stalled[uid] = (u.pos, proofs, serial)
        elif u.order.verb != "move":
            del watch[uid]
    if not watch:
        memory.pop("move_watch", None)
