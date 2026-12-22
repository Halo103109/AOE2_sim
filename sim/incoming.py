"""Remember observed hostile ranged launches, independent of hit or miss.

The target owner may identify a shooter only if that object was visible at
the action boundary. No projectile path, hidden firing coordinates, opponent
object handles, or target identities cross the seat boundary.
"""


class Incoming:
    def __init__(self, config):
        if config:
            raise ValueError("incoming takes no options")
        self.history = {}

    def launch(self, w, source, victim):
        owner = victim.owner
        if w.allied(owner, source.owner) or source.id not in w.players[owner].visible:
            return
        # At most one entry per source type and victim seat. Re-insertion
        # retains release order for several launches in the same world step.
        records = self.history.setdefault(owner, {})
        records.pop(source.kind, None)
        records[source.kind] = (w.tick, source.owner, source.kind, victim.kind)

    def public(self, owner):
        return tuple(self.history.get(owner, {}).values())

    def state(self):
        return {"launches": [[owner, list(self.public(owner))] for owner in sorted(self.history)]}
