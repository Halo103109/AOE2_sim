"""Bounded local traces. Only scalar event fields, no script contents."""
from collections import deque
from hashlib import sha256
from json import dumps


class Trace:
    def __init__(self, limit=256):
        if type(limit) is not int or not 0 <= limit <= 65536:
            raise ValueError("invalid event limit")
        self.recent = deque(maxlen=limit)
        self.total = 0
        self.chain = bytes(32)

    def add(self, tick, seat, rule, op, **data):
        event = dict(tick=tick, seat=seat, rule=rule, op=op, **data)
        if len(event) > 32 or any(len(k) > 64 or type(v) not in (int, float, bool, str, type(None))
                                  or isinstance(v, str) and len(v) > 128
                                  for k, v in event.items()):
            raise ValueError("invalid trace fields")
        blob = dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        self.chain = sha256(self.chain + blob).digest()
        self.total += 1
        self.recent.append(event)

    def snapshot(self):
        return dict(total=self.total, sha256=self.chain.hex(),
                    events=[dict(x) for x in self.recent])


def first_difference(a, b):
    for i in range(max(len(a), len(b))):
        left, right = a[i] if i < len(a) else None, b[i] if i < len(b) else None
        if left != right:
            return dict(index=i, left=left, right=right)
    return None
