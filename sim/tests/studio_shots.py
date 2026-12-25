"""Short real fights for the Studio shot display: public, synthetic rules and a few ticks each.

``film(name)`` runs a fight through ``Battle`` and returns the frames of the referee view with
the kernel's own facts beside them. ``python -B -m sim.tests.studio_shots`` prints all of them
for studio/tests/combat.test.mjs. With ``--aims`` it instead reads ``[kind, x, y, dx, dy]`` rows
from stdin and prints ``combat.separation`` and ``combat.can_fire`` for a target without a body.
"""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace

from sim import Grid, Order, Rules, Slot, World
from sim.combat import can_fire, separation
from sim.studio.battle import Battle
from sim.studio.weapons import describe

GUN = dict(hp=60, speed=1, sight=14, radius=.25, attack=20, reach=8, reload=9, windup=.25)
RULES = Rules.from_dict({"schema": "sim.rules.v1", "label": "synthetic shots", "types": {
    "hall": dict(hp=900, footprint=2),
    "gun": dict(GUN, group="siege"),                              # hits at once until researched
    "mortar": dict(GUN, projectile=8, group="siege"),
    "wild": dict(GUN, projectile=8, accuracy=0, group="siege"),   # never flies where it aims
    "blade": dict(GUN, reach=.5, group="infantry"),
    "chaser": dict(GUN, reach=5, projectile=8, group="siege"),
    "shy": dict(GUN, minimum=3, projectile=8, group="siege"),
    "fort": dict(hp=900, footprint=6, footprint_height=2, sight=14, attack=9, reach=7, minimum=2,
                 projectile=8, reload=9),
    "post": dict(hp=900, footprint=6, footprint_height=2, sight=14, attack=9, reach=3, reload=9),
    "dummy": dict(hp=500, speed=1, radius=.25, sight=2, attack=0),
    "runner": dict(hp=500, speed=3, radius=.25, sight=2, attack=0)},
    "techs": {"powder": dict(producer="hall", age=1, seconds=1, effects=[{"targets": ["gun"], "add": {"projectile": 3}}]),
              "beam": dict(producer="hall", age=1, seconds=1, effects=[{"targets": ["mortar"], "add": {"projectile": -8}}])}})
AREA = dict(radius=1.0, falloff="flat")
KINDS = ("gun", "mortar", "wild", "blade", "chaser", "shy", "fort")


def systems(on_miss="none", *, moving=True):
    out = {"battlefield": {"weapons": {k: dict(AREA, on_miss=on_miss) for k in KINDS}}}
    if moving:
        out["projectiles"] = {"default": {"mode": "line", "spread": .1},
                              "weapons": {k: {"mode": "ground", "radius": .1, "spread": .7}
                                          for k in ("gun", "wild", "mortar")}}
    return out


# name: attacker, its position, enemies, systems, techs of seat 1, ticks
FIGHTS = {
    "instant": ("gun", (6, 10), [("dummy", (12, 10))], systems(), (), 6),
    "researched": ("gun", (6, 10), [("dummy", (12, 10))], systems(), ("powder",), 14),
    "disarmed": ("mortar", (6, 10), [("dummy", (12, 10))], systems(), ("beam",), 5),
    "default": ("chaser", (6, 10), [("dummy", (10, 10))], systems(), (), 8),
    "dud": ("wild", (6, 10), [("dummy", (12, 10))], systems(), (), 10),
    "stray": ("wild", (6, 10), [("dummy", (12, 10)), ("dummy", (10.4, 12.9))], systems("splash"), (), 10),
    "empty": ("wild", (6, 10), [("dummy", (12, 10))], systems("splash"), (), 10),
    "pursuit": ("chaser", (4, 10), [("dummy", (13.75, 10))], systems(), (), 3),
    "retreat": ("shy", (10, 10), [("dummy", (11, 10))], systems(), (), 2),
    "fixed": ("post", (6, 10), [("dummy", (16, 10))], systems(), (), 3),
    "legacy": ("mortar", (6, 10), [("dummy", (12, 10)), ("dummy", (12, 10.8))], systems(moving=False), (), 10),
    "legacy_dud": ("wild", (6, 10), [("dummy", (12, 10))], systems(moving=False), (), 10),
    "melee": ("blade", (11.2, 10), [("dummy", (12, 10)), ("dummy", (12, 10.8))], systems(), (), 5),
}


def world(name):
    kind, pos, foes, settings, techs, _ = FIGHTS[name]
    w = World(Grid.plain(30, 20), [Slot(1, techs=techs), Slot(2)], hz=4, seed=5, rules=RULES, systems=settings)
    me = w.spawn(1, kind, pos)
    targets = [w.spawn(2, k, p) for k, p in foes]
    w._refresh()
    receipts = w.issue({1: [Order(me, "attack", w.contact_id(1, targets[0]))]})
    assert not [r for r in receipts if r[2]], receipts
    return w, me, targets


def driver(w):
    """The orders given in ``world`` stand. No controller adds any."""
    return Battle(SimpleNamespace(world=w, periods=dict.fromkeys(w.players, 1), scripts={}, source={},
                                  controllers=dict.fromkeys(w.players, lambda view: ()), mode="arena"))


def film(name):
    w, me, targets = world(name)
    battle, steps = driver(w), []
    for _ in range(FIGHTS[name][-1]):
        start, health = len(w.events), {k: u.hp for k, u in w.units.items()}
        battle._step()
        a, b = w.units[me], w.units[targets[0]]
        steps.append(dict(
            frame=battle.snapshot(), events=w.events[start:],
            lost={f"u{k}": hp - w.units[k].hp for k, hp in health.items() if hp != w.units[k].hp},
            gap=separation(a, b, w.spec(a), w.spec(b)), fires=can_fire(a, b, w.spec(a), w.spec(b))))
    return dict(attacker=f"1:u{me}", target=f"2:u{targets[0]}", steps=steps, checksum=w.checksum())


def units(settings):
    weapons, combat = describe(RULES, settings)
    return [dict(kind=k, label=k, group=s.group, medium=s.medium, footprint=s.footprint, radius=s.radius,
                 dimensions=list(s.dimensions) if s.footprint else [0, 0], **weapons[k])
            for k, s in RULES.types.items()], combat


def document():
    out = {}
    for name in FIGHTS:
        rows, combat = units(FIGHTS[name][3])
        out[name] = dict(film(name), units=rows, combat=combat)
    return out


def judge(rows):
    """The engine's verdict on preview points, for a target that is a point."""
    point = Rules.from_dict({"schema": "sim.rules.v1", "label": "point", "techs": {}, "types": {
        "point": dict(hp=1, speed=1, radius=1e-12)}}).types["point"]
    for kind, x, y, dx, dy in rows:
        spec = RULES.types[kind]
        a = SimpleNamespace(x=x, y=y, builders_needed=0, capacity_used=0)
        b = SimpleNamespace(x=x+dx, y=y+dy)
        yield dict(gap=separation(a, b, spec, point), fires=bool(can_fire(a, b, spec, point)))


if __name__ == "__main__":
    print(json.dumps(list(judge(json.load(sys.stdin))) if "--aims" in sys.argv else document(), ensure_ascii=False))
