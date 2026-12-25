"""Kernel answers for studio/tests/combat.test.mjs, from public and synthetic rules only.

``python -B -m sim.tests.studio_combat`` prints one JSON document. It starts no world.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from sim.battlefield import Battlefield, _falloff_factor
from sim.combat import can_target, damage, separation
from sim.rules import Rules
from sim.studio.weapons import describe

SIM = Path(__file__).resolve().parents[1]
CLASSES = Rules.from_dict({"schema": "sim.rules.v1", "label": "synthetic classes", "techs": {}, "types": {
    # 8 meets negative armour, 11 is missing on the rider, 30 is carried by nobody.
    "lancer": dict(hp=50, speed=1, attack=4, attacks={"4": 4, "8": 22, "11": 1, "30": 9}, armors={"4": 0, "3": 0, "1": 0}),
    "rider": dict(hp=100, speed=1.4, attack=10, group="cavalry", radius=.4, attacks={"4": 10}, armors={"4": 2, "3": 2, "8": -3}),
    "bow": dict(hp=30, speed=1, attack=6, pierce=True, reach=5, projectile=7, attacks={"3": 6, "1": 2}, armors={"4": 0, "3": 0, "15": 0}),
    "hut": dict(hp=500, footprint=3, footprint_height=2, armors={"4": 0, "3": 8, "11": 0}),
    "plain": dict(hp=30, speed=1, attack=5, armor=1, bonus={"cavalry": 7, "hut": 3}),
    "boat": dict(hp=90, speed=1, medium="water", attack=5, reach=.5, group="ship")}})


def rows(rules, settings=None):
    weapons, combat = describe(rules, settings)
    units = [dict(kind=k, label={"rider": "骑手"}.get(k, k), group=s.group, medium=s.medium, footprint=s.footprint,
                  radius=s.radius, dimensions=list(s.dimensions) if s.footprint else [0, 0], **weapons[k])
             for k, s in rules.types.items()]
    pairs = [(a, b) for a in rules.types.values() for b in rules.types.values()]
    return dict(units=units, combat=combat, damage=[damage(a, b) for a, b in pairs],
                allowed=[can_target(a, b) for a, b in pairs])


def falloffs():
    settings = {f"{mode}-{inner}": dict(radius=2.0, inner_radius=inner, falloff=mode, scale=.8,
                                        edge_scale=.8 if mode == "flat" or inner == 2.0 else .25)
                for mode in ("flat", "linear", "quadratic") for inner in (0.0, .5, 2.0)}
    for name, weapon in Battlefield({"weapons": settings}).weapons.items():
        raw = dict(radius=weapon.radius, inner_radius=weapon.inner_radius, falloff=weapon.falloff,
                   scale=weapon.scale, edge_scale=weapon.edge_scale)
        for i in range(24):
            yield dict(weapon=raw, distance=i / 10, factor=_falloff_factor(weapon, i / 10))


def gaps(units):
    types = CLASSES.types
    for a in units:
        for b in units:
            for dx, dy in ((9, 0), (7, 8), (0, 6.5), (5.2, 1.1)):
                first, second = SimpleNamespace(x=0, y=0), SimpleNamespace(x=dx, y=dy)
                yield dict(a=a, b=b, dx=dx, dy=dy,
                           gap=separation(first, second, types[a["kind"]], types[b["kind"]]))


def document():
    standard = Rules.load(SIM / "standard.json")
    book = json.loads((SIM / "combined.json").read_text(encoding="utf8"))
    bursts = json.loads((SIM / "examples" / "bursts.json").read_text(encoding="utf8"))
    classes = rows(CLASSES)
    return dict(books=dict(reference=rows(Rules.load()), standard=rows(standard), classes=classes,
                           match=rows(standard, book["systems"]), bursts=rows(standard, bursts["systems"])),
                falloff=list(falloffs()), gaps=list(gaps(classes["units"])))


if __name__ == "__main__":
    print(json.dumps(document(), ensure_ascii=False))
