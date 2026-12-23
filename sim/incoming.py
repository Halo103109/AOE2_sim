"""Remember observed hostile ranged launches, independent of hit or miss.

The target owner may identify a shooter only if that object was visible at
the action boundary. No projectile path, hidden firing coordinates, opponent
object handles, or opponent target identities cross the seat boundary.
"""

from collections import deque

from .projectiles import Flight


class Incoming:
    def __init__(self, config):
        if (not isinstance(config, dict) or config.keys() - {"threats", "reactions"}
                or "threats" in config and config["threats"] not in ("release", "damage")):
            raise ValueError("incoming threats must be release or damage")
        self.threat_mode = config.get("threats")
        self.reactions = config.get("reactions", False)
        if type(self.reactions) is not bool or self.reactions and self.threat_mode != "damage":
            raise ValueError("incoming reactions require damage threats")
        self.signals = {}
        self.threats = {}
        self.history = {}
        self.moves = {}
        self.runs = {}

    def _remember(self, w, victim, player, kind):
        entries = self.threats.setdefault(victim.owner, deque())
        while entries and entries[0][0] <= w.tick - 10*w.hz:
            entries.popleft()
        entries.append((w.tick, player, kind, victim.kind, victim.pos, victim.id))

    def damage(self, w, hit, victim):
        """Record own actual injuries, including fatal hits and area damage.

        An unseen shooter cannot be identified from the referee's damage
        record. The release variant only counts observed direct attempts.
        """
        if self.threat_mode == "damage":
            known = hit.source in w.players[victim.owner].visible or hit.owner == victim.owner
            self._remember(w, victim, hit.owner if known else -1, hit.kind if known else "")

    def recent(self, w, owner):
        entries = self.threats.get(owner, ())
        if not entries:
            return ()
        cutoff = w.tick - 10*w.hz
        if entries[0][0] > cutoff:
            return tuple(entries)
        return tuple(e for e in entries if e[0] > cutoff) or (entries[-1],)

    def focus(self, source, target):
        # A command to stop does not erase the last target's count. A new
        # target resets the owning seat's run even before the first blow.
        key = (source.owner, source.id)
        if key in self.runs and self.runs[key][0] != target.id:
            del self.runs[key]

    def strike(self, w, source, target):
        """One committed attack per volley, independent of projectile or splash count."""
        if self.threat_mode == "release" and source.id in w.players[target.owner].visible:
            self._remember(w, target, source.owner, source.kind)
        for seat, player in w.players.items():
            if seat != source.owner and (source.id not in player.visible
                    or target.owner != seat and target.id not in player.visible):
                continue
            key = (seat, source.id)
            previous, n = self.runs.get(key, (None, 0))
            self.runs[key] = (target.id, n + 1 if previous == target.id else 1)

    def moved(self, w, unit):
        for seat, player in w.players.items():
            if seat == unit.owner or unit.id in player.visible:
                self.moves[seat, unit.id] = w.tick

    def remove(self, w, unit):
        for seat in w.players:
            self.runs.pop((seat, unit.id), None)
            self.moves.pop((seat, unit.id), None)

    def activity(self, w, seat):
        """Sparse movement, visible attempts and own production. No target IDs."""
        player = w.players[seat]
        entries = []
        for unit in w.units.values():
            if unit.owner != seat and unit.id not in player.visible:
                continue
            moved = self.moves.get((seat, unit.id), 0)
            count = self.runs.get((seat, unit.id), (None, 0))[1]
            percent = 0
            if unit.owner == seat and unit.queue:
                first = unit.queue[0]
                item = player.definitions.get(first.item) or player.types[first.item]
                length = max(1, w.ticks(item.seconds))
                percent = max(0, min(100, (length-first.ticks)*100 // length))
            if moved or count or percent:
                handle = unit.id if unit.owner == seat else player.handles[unit.id]
                entries.append((unit.owner, handle, moved, count, percent))
        # Do not reveal referee insertion order via the order of observations.
        return tuple(sorted(entries))

    def launch(self, w, source, victim):
        owner = victim.owner
        if w.allied(owner, source.owner) or source.id not in w.players[owner].visible:
            return
        if self.reactions:
            # Only the public contact as it appeared before the world step.
            # Private source IDs join releases to active flights inside the referee.
            contact = w.players[owner].memory[source.id]
            key = (w.tick, source.id, victim.id)
            self.signals[key] = (owner, contact.kind, contact.pos)
        # At most one entry per source type and victim seat. Re-insertion
        # retains release order for several launches in the same world step.
        records = self.history.setdefault(owner, {})
        records.pop(source.kind, None)
        records[source.kind] = (w.tick, source.owner, source.kind, victim.kind)

    def settle(self, w):
        if self.signals:
            active = {(s.start, s.source, s.target) for s in w.shots
                      if isinstance(s, Flight) and s.target not in s.struck}
            self.signals = {k: row for k, row in self.signals.items() if k in active}

    def warnings(self, owner):
        """One cue per observed volley, without aim, outcome, target handle of another seat or ETA."""
        return tuple(sorted({(tick, uid, kind, pos)
                             for (tick, _, uid), (seat, kind, pos) in self.signals.items()
                             if owner == seat}))

    def public(self, owner):
        return tuple(self.history.get(owner, {}).values())

    def state(self):
        extra = {}
        if self.threat_mode:
            extra = {"threat_mode": self.threat_mode,
                     "threats": [[seat, list(rows)] for seat, rows in sorted(self.threats.items())]}
        if self.reactions:
            extra["signals"] = [[*k, *v] for k, v in sorted(self.signals.items())]
        return {**extra, "launches": [[owner, list(self.public(owner))] for owner in sorted(self.history)],
                "moves": [[*key, tick] for key, tick in sorted(self.moves.items())],
                "runs": [[*key, *row] for key, row in sorted(self.runs.items())]}
