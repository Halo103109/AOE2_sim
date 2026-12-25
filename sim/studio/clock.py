"""Monotonic pacing only. No skipped physics or policy updates."""
from .battle import SPEEDS


class Pacer:
    def __init__(self):
        self.reset(0)

    def reset(self, now):
        self.last = self.start = now
        self.pending = self.advanced = self.actual = 0.

    def due(self, now, hz, speed):
        if speed not in SPEEDS or hz <= 0 or now < self.last:
            raise ValueError("invalid pacing inputs")
        # A blocked tab/slow machine must not queue a minute of catch-up work.
        span, self.last = min(.25, now - self.last), now
        if speed == 0:
            return 8
        self.pending = min(8., self.pending + span * hz * speed)
        ticks = int(self.pending + 1e-9)
        self.pending = max(0., self.pending - ticks)
        return ticks

    def defer(self, ticks):
        """Due ticks that a stopped batch did not run stay due, within the same limit."""
        self.pending = min(8., self.pending + ticks)

    def measure(self, now, delta, hz):
        self.advanced += delta / hz
        if now - self.start >= 1.:
            self.actual = round(self.advanced / (now - self.start), 2)
            self.start = now
            self.advanced = 0.
        return self.actual
