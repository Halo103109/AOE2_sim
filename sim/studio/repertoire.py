"""What each mobile type can really be seen doing under one set of rules, for display only.

Derived from the rules and the attached modules, never from a name or from the original game.
A type without an entry has no action here: this engine gives it nothing to do but stand and move.
"""
from __future__ import annotations

from .activity import FOOD_WORK
from ..systems import Systems, enabled


def _food(source):
    return next((act for act, words in FOOD_WORK if words.search(source.lower())), "gather")


def deeds(rules, systems=None):
    """``{type: (act, ...)}`` with the act names of :mod:`sim.studio.activity`."""
    modules = Systems(systems) if enabled(systems) else None

    def module(name):
        return getattr(modules, name) if modules else None
    harvest, trade, field, relics = map(module, ("harvest", "exchange", "battlefield", "objectives"))
    traders = {trade.config["trade_cart"], trade.config["trade_ship"]} if trade else ()
    result = {}
    for kind, spec in rules.types.items():
        if spec.footprint:
            continue
        acts = []
        for resource in spec.gathers:
            if resource != "food":
                acts.append({"wood": "chop", "gold": "mine", "stone": "mine"}.get(resource, "gather"))
            elif spec.medium == "water":
                acts.append("fish")
            else:
                if any(row[0] == "food" and rules.types[name].medium == spec.medium
                       for name, row in rules.supplies.items()):
                    acts.append("farm")
                named = [_food(name) for name, source in harvest.sources.items()
                         if "food" in source.kinds and (source.gatherers is None or kind in source.gatherers)] if harvest else []
                acts.extend(named or ["gather"])
        if spec.gathers:
            if spec.medium == "land":
                acts.append("build")
                if module("construction"):
                    acts.append("repair")
            acts.append("unload")
        if kind in traders:
            acts += ["load", "unload"]
        if spec.transport:
            acts += ["board", "land"]
        if field and kind in field.healers:
            acts.append("heal")
        if relics and kind in relics.carriers:
            acts += ["take", "store"]
        if spec.attack:
            acts.append("strike")
        result[kind] = tuple(dict.fromkeys(acts))
    return result
