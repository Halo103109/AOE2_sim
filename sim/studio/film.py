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
``shots``  ``[tick, source, owner, x, y, aimx, aimy, due]`` per missile that left, and ``[tick, -n]``
           when the n-th of them ended, which may be before it was due.
``hits``   ``[tick, x, y, owner, result, radius, source, kind, exploded]`` per arrival, apart from firing.

``acts`` of a seat are those of its own units. Missiles and arrivals are for the referee only, like
the pictures of them.
"""
from __future__ import annotations

from collections import deque
import json

from .activity import BEATS, MOMENTS, rows

BUDGET = 12 * 1024**2     # bytes of rows in one replay, beside the pictures
RECENT = 8000             # rows kept for a page that connects again
SLACK = .02               # part of a cycle by which a row may differ from the measured position
CUT = ("fell", "inside", "gone")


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
        self.kept = dict(acts=[], shots=[], hits=[])    # encoded, for the replay
        self.last = {}          # uid -> (what is shown, row)
        self.air, self.count = {}, 0
        self.base = {}          # uid -> last row that has left ``recent``
        self.recent, self.held, self.first = deque(), 0, self.tick
        self.seq = self.sent = self.lost = 0
        self._add(*self._read(battle, False))

    # ----- one tick ------------------------------------------------------------------
    def note(self, battle):
        """Call after every tick, and after an edit by hand. Twice for one tick is harmless."""
        fresh = battle.world.tick != self.tick
        self.tick = battle.world.tick
        self._add(*self._read(battle, fresh))

    def _read(self, battle, fresh):
        w, tracks, out, seen = battle.world, battle.tracks, [], set()
        for owner in w.players:
            for uid, view in rows(w, tracks, owner).items():
                seen.add(uid)
                if uid in self.last and (was := self.last[uid][1][2]) != owner:
                    out.append([w.tick, uid, was, "gone"])      # changed hands: another unit to the page
                    del self.last[uid]
                if row := self._unit(w, w.units[uid], view, tracks.get(uid, {}), fresh):
                    out.append(row)
        for uid in [k for k in self.last if k not in seen]:
            shown, old = self.last[uid]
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
        return out, shots, hits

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

    def _add(self, acts, shots, hits):
        parts = dict(acts=acts, shots=shots, hits=hits)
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
        self.seq += 1
        n = len(acts) + len(shots) + len(hits)
        if n:
            self.recent.append((self.seq, self.tick, acts, shots, hits))
            self.held += n
        while self.held > RECENT and len(self.recent) > 1:
            self.lost, tick, gone, *rest = self.recent.popleft()
            self.held -= len(gone) + sum(map(len, rest))
            self.first = tick
            for row in gone:
                if row[3] in CUT:
                    self.base.pop(row[1], None)
                else:
                    self.base[row[1]] = row

    # ----- readers -------------------------------------------------------------------
    def news(self, seat=None, *, whole=False):
        """Rows for the page since the last call, or everything recent for a page that starts anew."""
        whole = whole or self.sent < self.lost
        batch = [row for row in self.recent if whole or row[0] > self.sent]
        self.sent = self.seq
        own = (lambda row: True) if seat is None else (lambda row: row[2] == seat)
        out = dict(to=self.tick, acts=[row for _, _, acts, *_ in batch for row in acts if own(row)])
        if whole:
            out["from"] = self.first
            out["base"] = [_moved(row, self.first) for row in self.base.values() if own(row)]
        if seat is None:
            # Missiles count from the start of the battle, so their ends need no table of open ones.
            out.update(shots=[row for *_, shots, _ in batch for row in shots], hits=[row for *_, hits in batch for row in hits])
            if out["shots"]:
                out["shot"] = self._ordinal(batch)
        return out

    def _ordinal(self, batch):
        """Number of the first missile in this batch."""
        return self.count - sum(row[1] >= 0 for *_, shots, _ in batch for row in shots) + 1

    def write(self, stream):
        stream.write(b'{"from":%d,"to":%d,"complete":%s' % (self.start, self.end, b"false" if self.full else b"true"))
        for name, parts in self.kept.items():
            stream.write(b',"%s":[' % name.encode())
            for i, part in enumerate(parts):
                stream.write(b"," * bool(i) + part)
            stream.write(b"]")
        stream.write(b"}")


def _moved(row, tick):
    """The same state, told from a later tick. Only a running cycle depends on its own tick."""
    if row[0] >= tick or row[3] in MOMENTS:
        return row
    row = row[:]
    if row[3] in BEATS and len(row) > 7 and row[7] is not None:
        row[6] = round(row[6] + row[7] * (tick - row[0]), 3)
    row[0] = tick
    return row
