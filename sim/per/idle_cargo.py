"""Optional PER helper for a load still held after work was interrupted.

Runs after normal allocation. Work elsewhere on the map does not establish
that this particular carrier has a job. Only the seat's own observations and
the public terrain are used.
"""
from ..map import CARDINAL, Grid
from ..reach import DEFAULTS, regions


def _waiting(view, previous, bank, reserved):
    before = {u.id: u for u in previous.own if u.cargo and not u.inside and u.order.verb == "idle"}
    if not before:
        return
    # When sites still have slots, give ordinary allocation the existing
    # retry interval since the last accepted task. This is command age,
    # not a claim about uninterrupted idle time between observations.
    grace = 0
    if any(bank.slots.values()):
        grace = bank.reach.retry if bank.reach else DEFAULTS["retry_s"] * view.hz
    last = {uid: (n, t) for uid, n, t in previous.commands}
    current = {uid: (n, t) for uid, n, t in view.commands}
    for u in bank.workers:
        old = before.get(u.id)
        if (not old or not u.cargo or u.inside or not u.finished or u.order.verb != "idle"
                or u.id in reserved or u.id in bank.sent or u.kind != "villager"
                or bank.types[u.kind].medium != "land" or u.pos != old.pos
                or u.cargo != old.cargo or u.cargo_kind != old.cargo_kind):
            continue
        # Even a second idle order may be a fresh instruction from the operator.
        stamp = current.get(u.id)
        if stamp and stamp == last.get(u.id) and view.tick - stamp[1] >= grace:
            yield u


def return_loads(service, frame, previous, reserved):
    """Only issue ordinary drop orders, and only to a known accessible depot."""
    bank, view = service.bank, service.view
    areas = None
    accepts = {}
    for u in _waiting(view, previous, bank, reserved):
        if areas is None:
            # The conservative route layer closes known trees and foreign gates.
            grid = service._arrival_grids()[2]
            closed = frozenset(c for c, key in grid.solid.items() if key not in grid.walkable)
            areas = regions(tuple(grid.rows), closed | grid.forest, "land")
        if u.cargo_kind not in accepts:
            accepts[u.cargo_kind] = areas.around(
                (x + dx, y + dy)
                for d in view.own if d.finished and not d.inside
                if (spec := bank.types[d.kind]).medium == "land" and spec.footprint
                and u.cargo_kind in spec.accepts
                for x, y in Grid.footprint(d.pos, spec.dimensions)
                for dx, dy in CARDINAL
            )
        if not areas.start(u.pos).isdisjoint(accepts[u.cargo_kind]):
            frame.approximate("labor:idle-cargo-drop")
            bank.send(u, "drop")
