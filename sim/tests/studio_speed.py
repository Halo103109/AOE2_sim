"""Where the time of a Studio match goes, on PUBLIC STAND-IN data. A report, not a test: nothing here can fail.

    python -B -m sim.tests.studio_speed [--scenes small,large,huge,match,per,dual_per,wildlife] [--repeat 2]

Every row runs the same ticks from the same opening, in one thread and without a browser. Times are CPU
milliseconds per tick, so another busy process disturbs them little. ``rate`` is match seconds per CPU second,
the most that this scene can reach here. ``block`` is the longest single pulse in milliseconds: no command and no
picture gets through during it. ``headless`` is sim.run without anything of Studio. Run the file from another
checkout (``cd OTHER && python -B THIS_FILE``) to compare two versions with the same script.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys
import time

if __package__ in (None, ""):
    sys.path[0] = os.getcwd()

from sim.tests import studio_standin as standin

PER = """(defrule (true) => (set-goal 1 1) (enable-timer 1 5) (disable-self))
(defrule (timer-triggered 1) => (disable-timer 1) (enable-timer 1 7) (set-goal 2 1))
(defrule (can-train villager) => (train villager))
"""


def arena(n):
    cols = max(4, int(n ** .5))
    units = [dict(owner=o, kind=k, pos=[round(x + 1.2 * (i % cols), 2), round(3 + 1.4 * (i // cols), 2)])
             for o, k, x in ((1, "archer", 4), (2, "skirmisher", 34)) for i in range(n)]
    return dict(mode="arena", limit_s=300, seats=[{}, {}], rows=["." * 60] * 40, units=units)


def match(*, wildlife=False, **first):
    cfg = dict(mode="match", limit_s=1800, seats=[dict(difficulty="extreme", **first), dict(difficulty="extreme")])
    if wildlife:
        cfg["wildlife"] = True
    return cfg


SCENES = dict(small=(arena(16), 160), large=(arena(64), 64), huge=(arena(200), 24),
              match=(match(), 400), per=(match(ai="p"), 400),
              dual_per=(dict(mode="match", limit_s=1800,
                             seats=[dict(difficulty="extreme", ai="p"), dict(difficulty="extreme", ai="p")]), 200),
              wildlife=(match(wildlife=True), 200))


class Meter:
    """CPU seconds inside some functions, without what they call among themselves."""
    def __init__(self):
        self.spent, self.stack = Counter(), []

    def wrap(self, owner, name, label):
        original = getattr(owner, name)

        def timed(*args, **kw):
            start = time.thread_time()
            self.stack.append(0.)
            try:
                return original(*args, **kw)
            finally:
                whole, inner = time.thread_time() - start, self.stack.pop()
                self.spent[label] += whole - inner
                if self.stack:
                    self.stack[-1] += whole
        setattr(owner, name, timed)


def measure(name, speed, display, scripts, profiles):
    from sim.run import run
    from sim.studio import room as module
    from sim.studio.archive import encoded
    from sim.studio.room import Room
    from sim.studio.scenes import build
    config, ticks = SCENES[name]
    pack = getattr(module, "packed", None) or getattr(sys.modules["sim.studio.archive"], "packed", encoded)
    if speed is None:
        s = build(config, profiles[config["mode"]], scripts=scripts)
        start = time.thread_time()
        run(s.world, s.controllers, interval=1, until=ticks / s.world.hz)
        spent, w = time.thread_time() - start, s.world
        return dict(ticks=w.tick, total=spent * 1e3 / w.tick, rate=w.tick / w.hz / spent)
    room = Room(profiles, None, scripts)
    room.command(dict(id=1, op="load", config=config, speed=speed))
    if display == "fast":
        room.command(dict(id=2, op="display", display=display))
    room.command(dict(id=3, op="play"))
    b, meter, pictures, size, block = room.battle, METER, 0, 0, 0.
    meter.spent.clear()
    for k, policy in b.s.controllers.items():
        b.s.controllers[k] = Timed(policy)
    start = time.thread_time()
    while b.running and b.world.tick < ticks:
        before = time.thread_time()
        message = room.pulse()
        if message:
            pictures += 1
            size = max(size, len(pack(message)))
        block = max(block, time.thread_time() - before)
        if speed:
            time.sleep(.004)
    spent = time.thread_time() - start
    n = b.world.tick
    return dict(ticks=n, total=spent * 1e3 / n, rate=n / b.world.hz / spent, block=block * 1e3, pictures=pictures,
                kb=size / 1024, **{k: v * 1e3 / n for k, v in meter.spent.items()})


class Timed:
    """A controller whose calls count as AI. Everything else is still the controller's own."""
    def __init__(self, policy):
        self.__dict__["policy"] = policy

    def __call__(self, view):
        return METER_AI(self.policy, view)

    def __getattr__(self, name):
        return getattr(self.policy, name)


class AI:
    @staticmethod
    def call(policy, view):
        return policy(view)


METER = Meter()


def METER_AI(policy, view):
    return AI.call(policy, view)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenes", default=",".join(SCENES))
    parser.add_argument("--repeat", type=int, default=2, help="the first round is cold")
    options = parser.parse_args()
    print(standin.NOTICE, file=sys.stderr)
    with standin.pinned():
        from sim.per.sources import MappingSource
        from sim.studio import archive, battle, branch, room
        from sim.studio.packages import LocalAI
        profiles = standin.profiles()
        scripts = {"p": LocalAI("公开短脚本", MappingSource({"p.per": PER.encode()}), "p.per")}
        METER.wrap(battle.Battle, "_step", "world")
        METER.wrap(AI, "call", "ai")
        METER.wrap(battle.Battle, "snapshot", "snapshot")
        METER.wrap(archive, "encoded", "json")
        METER.wrap(archive.zlib, "compress", "zlib")
        METER.wrap(branch.Points, "capture", "points")
        if hasattr(archive, "Film"):
            METER.wrap(archive.Film, "note", "film")
            METER.wrap(archive.Film, "news", "film")
        for name in options.scenes.split(","):
            for turn in range(options.repeat):
                rows = [("headless", None, None), ("max", 0, "smooth")]
                rows += [("max-fast", 0, "fast")] * hasattr(room, "DISPLAYS")
                for label, speed, display in rows:
                    row = measure(name, speed, display, scripts, profiles)
                    print(json.dumps(dict(scene=name, run="cold" if not turn else "warm", mode=label,
                                          **{k: round(v, 2) for k, v in row.items()})), flush=True)


if __name__ == "__main__":
    main()
