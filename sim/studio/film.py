"""When each displayed deed really happened, independent of how many pictures are kept.

A replay keeps few pictures: every fourth tick of a match, fewer when it is long. A page gets at
most some twenty a second. Neither can tell when a shot left in between. ``Film`` therefore looks
at every tick of a watched battle and writes one short row whenever what a unit is seen doing
changes. It only reads the world, after the step, and nothing but Studio creates one.

``acts``   ``[tick, id, owner, act, face, on, a, b, load, amount, crew, why]``, trailing nulls cut.
           The row holds until the next row of that unit. ``a`` and ``b`` depend on ``act``:

           ``strike``              a: first tick at which it may attack again
           ``aim``                 a, b: ticks between which this wind-up runs, if it is not broken off
           work, walking, produce  a: position in the cycle at ``tick``, b: cycles per tick, both
                                   measured from executed work or distance (see ``activity.BEATS``)

           A deed of one moment has one row per event, so two shots are two rows, and a volley of
           several missiles is one. ``fell`` ends a unit: ``on`` is its kind, then x, y, size, group.
           ``inside`` and ``gone`` end its picture, too.
``loads``  ``[tick, id, owner, amount]`` when only the carried amount changed. A villager picks up a unit
           of wood every few seconds, so this is much shorter than another row in ``acts``.
``orders`` ``[tick, id, owner, verb]`` when the current order changed.
``aims``   ``[tick, id, owner, action, kind, seat, x, y, to x, to y]`` when the target, or what is done about
           it, changed: its kind and seat, where it stood and where the unit was going, as in
           ``inspection.details``. A cancelled attack leaves a row without a target. A target that only
           walks writes nothing, so its place is that of the row's tick and not of a later one.
``shots``  ``[tick, source, owner, x, y, aimx, aimy, due]`` per missile that left, and ``[tick, -n]``
           when the n-th of them ended, which may be before it was due.
``hits``   ``[tick, x, y, owner, result, radius, source, kind, exploded]`` per arrival, apart from firing.

``acts``, ``loads`` and ``orders`` of a seat are those of its own units. Aims, missiles and arrivals are for
the referee only, like the pictures of them.
"""
from __future__ import annotations

from collections import deque
import json

from .activity import BEATS, MOMENTS, rows
from .inspection import details

BUDGET = 12 * 1024**2     # bytes of rows in one replay, beside the pictures
RECENT = 8000             # rows kept per view for a page that connects again
SLACK = .02               # part of a cycle by which a row may differ from the measured position
CUT = ("fell", "inside", "gone")
OWN = ("acts", "loads", "orders")                   # what a seat hears of its own units
STREAMS = (*OWN, "aims", "shots", "hits")


def _trim(row):
    while row[-1] is None:
        row.pop()
    return row


def _dump(row):
    return json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


class Film:
    def __init__(self, battle, *, budget=BUDGET):
        self.budget, self.size = budget, 0
        self.start = self.end = self.tick = battle.world.tick
        self.full = False
        self.kept = {name: [] for name in STREAMS}      # encoded, for the replay
        self.last = {}          # uid -> (what is shown, row)
        self.said = {}          # uid -> dict(load, order, aim) as last written
        self.air, self.count = {}, 0
        self._referee = _Recent(self.tick, STREAMS)
        self._seats = {seat: _Recent(self.tick, OWN) for seat in battle.world.players}
        self._add(self._read(battle, False))

    # ----- one tick ------------------------------------------------------------------
    def note(self, battle):
        """Call after every tick, and after an edit by hand. Twice for one tick is harmless."""
        fresh = battle.world.tick != self.tick
        self.tick = battle.world.tick
        self._add(self._read(battle, fresh))

    def _read(self, battle, fresh):
        w, tracks, out, seen = battle.world, battle.tracks, [], set()
        loads, orders, aims, aimed = [], [], [], details(battle.world)
        for owner in w.players:
            for uid, view in rows(w, tracks, owner).items():
                seen.add(uid)
                if uid in self.last and (was := self.last[uid][1][2]) != owner:
                    out.append([w.tick, uid, was, "gone"])      # changed hands: another unit to the page
                    del self.last[uid]
                    self.said.pop(uid, None)
                u, said = w.units[uid], self.said.setdefault(uid, {})
                if row := self._unit(w, u, view, tracks.get(uid, {}), fresh):
                    out.append(row)
                    said["load"] = row[9] if len(row) > 9 else None
                elif (load := view.get("carrying", u.cargo) or None) != said["load"]:
                    said["load"] = load
                    loads.append([w.tick, uid, owner, load or 0])
                if said.get("order") != u.order.verb:
                    said["order"] = u.order.verb
                    orders.append([w.tick, uid, owner, u.order.verb])
                aim, at = _aim(u, aimed[owner, uid])
                if said.get("aim") != aim:
                    said["aim"] = aim
                    aims.append(_trim([w.tick, uid, owner, *aim[:3], *at]))
        for uid in [k for k in self.last if k not in seen]:
            shown, old = self.last[uid]
            self.said.pop(uid, None)
            if (u := w.units.get(uid)) and shown[0] == "inside":
                continue
            piece = tracks.get(uid, {}).get("fell")
            if u:
                self.last[uid] = ("inside",), old
                out.append([w.tick, uid, u.owner, "inside"])
                continue
            del self.last[uid]
            if piece:
                out.append([piece["tick"], uid, int(piece["owner"]), "fell", piece.get("face"), piece["kind"],
                            *(round(x, 3) for x in piece["pos"]), piece["size"], piece["group"]])
            else:
                out.append([w.tick, uid, old[2], "gone"])
        shots, hits = self._missiles(battle, fresh)
        return dict(acts=out, loads=loads, orders=orders, aims=aims, shots=shots, hits=hits)

    def _unit(self, w, u, view, track, fresh):
        act, tick, a, b = view["act"], w.tick, None, None
        load = view.get("cargo", u.cargo_kind if u.cargo else "") or None
        amount = view.get("carrying", u.cargo) if load else None
        if act == "strike":
            a = max(tick + 1, int(u.ready), int(u.windup))
        elif act == "aim":
            b = tick + view["aimIn"]
            a = b - w.ticks(w.players[u.owner].types[u.kind].windup)
        elif act in BEATS and "beat" in track:
            a, b = track["beat"]
        window = (a, b) if act in ("strike", "aim") else None
        shown = act, view.get("face"), view.get("on"), load, u.capacity_used, view.get("why"), window
        old = self.last.get(u.id)
        same = old is not None and old[0] == shown
        if same and act in BEATS and a is not None:
            _, row = old
            # The page runs on at the last pace. Correct it when the work did not.
            same = len(row) > 7 and row[7] is not None and abs(row[6] + row[7] * (tick - row[0]) - a) <= SLACK
        if same and not (fresh and act in MOMENTS):
            return None
        if act in BEATS and a is not None:
            a, b = round(a, 3), round(b, 5)
        row = [tick, u.id, u.owner, act, *shown[1:3], a, b, load, amount, u.capacity_used or None, view.get("why")]
        # Compare later ticks with exactly what the page was told.
        self.last[u.id] = shown, row
        return _trim(row[:])

    def _missiles(self, battle, fresh):
        if not fresh:
            return [], []
        w, tick, shots, now = battle.world, battle.world.tick, [], set()
        for shot in w.shots:
            moving = hasattr(shot, "at")
            key = shot.key if moving else id(shot)
            now.add(key)
            if key in self.air:
                continue
            _, start, origin = (shot, shot.start, shot.origin) if moving else battle.flight.get(key, (0, 0, None))
            if origin is None:
                continue
            due = start + shot.duration if moving else shot.due
            self.count += 1
            # Keep the shot itself: its identity stays its own while it is listed here.
            self.air[key] = self.count, shot, due
            shots.append([start, shot.source, shot.owner, *(round(x, 3) for x in (*origin, *shot.aim, due))])
        for key in [k for k in self.air if k not in now]:
            n, *_ = self.air.pop(key)
            shots.append([tick, -n])
        hits = [[tick, *(round(x, 3) for x in hit["pos"]), int(hit["owner"]), "arrive", 0, hit.get("source")]
                for hit in battle.hits]
        hits += [[tick, *(round(x, 3) for x in hit["point"]), hit["owner"], hit["result"], hit["radius"],
                  hit.get("source"), hit.get("kind"), hit.get("exploded")] for hit in battle.impacts]
        return shots, [_trim(row) for row in hits]

    def _add(self, parts):
        if not self.full:
            data = {name: b",".join(map(_dump, part)) for name, part in parts.items() if part}
            size = sum(len(raw) + 1 for raw in data.values())
            # A tick is kept whole or not at all. From here on the replay says that it does not know.
            self.full = self.size + size > self.budget
            if not self.full:
                self.size += size
                self.end = self.tick
                for name, raw in data.items():
                    self.kept[name].append(raw)
        self._referee.add(self.tick, parts)
        # Filter before counting rows. Hidden battles must not shorten a seat's
        # history or force a full update. Share the rows with the referee.
        seats = {}
        for name in OWN:
            for row in parts[name]:
                owner = row[2]
                if owner not in seats:
                    seats[owner] = {key: [] for key in OWN}
                seats[owner][name].append(row)
        for owner, own in seats.items():
            self._seats[owner].add(self.tick, own)

    @property
    def lost(self):
        return self._referee.lost

    def news(self, seat=None, *, whole=False):
        """Rows since this view's last call, or its retained history on reconnect."""
        view = self._referee if seat is None else self._seats.get(seat)
        if view is None:
            view = _Recent(self.start, OWN)
        out = view.news(self.tick, whole)
        if out.get("shots"):
            # Missiles count from the start of the battle, so their ends need no table of open ones.
            out["shot"] = self.count - sum(row[1] >= 0 for row in out["shots"]) + 1
        return out

    def write(self, stream):
        stream.write(b'{"from":%d,"to":%d,"complete":%s' % (self.start, self.end, b"false" if self.full else b"true"))
        for name, parts in self.kept.items():
            stream.write(b',"%s":[' % name.encode())
            for i, part in enumerate(parts):
                stream.write(b"," * bool(i) + part)
            stream.write(b"]")
        stream.write(b"}")


class _Recent:
    """One view's bounded live rows, resume state and delivery cursor."""

    def __init__(self, start, streams):
        self.streams = streams
        self.base = {}          # uid -> last row that has left ``recent``
        self.tasks = {key: {} for key in streams if key in ("loads", "orders", "aims")}
        self.recent, self.held, self.first = deque(), 0, start
        self.seq = self.sent = self.lost = 0

    def add(self, tick, parts):
        n = sum(map(len, parts.values()))
        if n:
            self.seq += 1
            self.recent.append((self.seq, tick, parts))
            self.held += n
        while self.held > RECENT and len(self.recent) > 1:
            self.lost, tick, gone = self.recent.popleft()
            self.held -= sum(map(len, gone.values()))
            self.first = tick
            for row in gone["acts"]:
                if row[3] in CUT:
                    for table in (self.base, *self.tasks.values()):
                        table.pop(row[1], None)
                else:
                    self.base[row[1]] = row
                    self.tasks["loads"].pop(row[1], None)       # the row itself names a newer load
            for name, table in self.tasks.items():
                table.update((row[1], row) for row in gone[name])

    def news(self, tick, whole):
        whole = whole or self.sent < self.lost
        batch = [row for row in self.recent if whole or row[0] > self.sent]
        self.sent = self.seq
        out = dict(to=tick)
        for name in self.streams:
            out[name] = [row for *_, parts in batch for row in parts[name]]
        if whole:
            out["from"] = self.first
            out["base"] = [_moved(row, self.first) for row in self.base.values()]
            for name, table in self.tasks.items():
                # An aim keeps the tick it is from: that dates the places in it.
                out[name] = [row if name == "aims" else [max(row[0], self.first), *row[1:]]
                             for row in table.values()] + out[name]
        return out


def _aim(u, seen):
    """``(what is told apart, places)`` of one unit's target. Places alone never make a new row."""
    spot, way = seen.get("aimPoint"), seen.get("destination")
    key = (seen["action"], seen.get("targetKind"), seen.get("targetOwner"), way is None, u.order, u.focus if spot else 0)
    return key, [None if p is None else round(p[i], 3) for p in (spot, way) for i in (0, 1)]


def _moved(row, tick):
    """The same state, told from a later tick. Only a running cycle depends on its own tick."""
    if row[0] >= tick or row[3] in MOMENTS:
        return row
    row = row[:]
    if row[3] in BEATS and len(row) > 7 and row[7] is not None:
        row[6] = round(row[6] + row[7] * (tick - row[0]), 3)
    row[0] = tick
    return row
