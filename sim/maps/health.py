"""Small, version-bound diagnostic correction for DE recorded buildings.

The two Dark Age caps can be checked against object headers. Later ages
follow the published civilization bonus and are not calibrated gameplay.
Neither the recording nor the library can supply an expression or an effect.
"""
from __future__ import annotations

from copy import copy
from dataclasses import replace
from functools import lru_cache

from ..rules import Rules

_BASE_188329 = "02d7d0dd0c1b8c9a21fe63f88185b1c8cf659e550277a1bf2e76cb50d5c27c82"
_CIV = "byzantines"
_TYPES = ("town_center", "house")
_AGES = ("feudal", "castle_age", "imperial")


def _eligible(source, slots, rules):
    return (rules.fingerprint == _BASE_188329
            and source.get("format") == "aoe2record" and source.get("build") == 188329
            and source.get("version") == "68.9" and source.get("custom") is False
            and source.get("allTechs") is False and not source.get("turbo")
            and all(s["age"] == 1 and s["civ"] for s in slots)
            and any(s["civ"] == _CIV for s in slots))


@lru_cache(maxsize=2)
def _adjusted(base):
    # Compute the bonus on *each age's* baseline. Research already adds
    # +200 and +150 to the house. Do not multiply an earlier bonus again.
    civs = base.export()["civilizations"]
    civ = civs[_CIV]
    previous = dict.fromkeys(_TYPES, 0)
    for i in range(4):
        types = base.profile(_CIV, _AGES[:i])[0]
        changes = []
        for kind in _TYPES:
            bonus = types[kind].hp * (i+1) // 10
            changes.append(dict(targets=[kind], add=dict(hp=bonus-previous[kind])))
            previous[kind] = bonus
        if i == 0:
            civ["effects"] = (*civ["effects"], *changes)
        else:
            triggers = civ.setdefault("on_research", {})
            triggers.setdefault(_AGES[i-1], []).extend(changes)
    return Rules(base.label, base.types.values(), base.techs.values(), base.rates, base.supplies, civs)


def projection(source, slots, base, issues):
    """Choose rules by public starting conditions, never by enemy health or visibility."""
    if not _eligible(source, slots, base):
        return {}, {}
    adjusted = _adjusted(base)
    types = adjusted.profile(_CIV)[0]
    caps = {k: types[k].hp for k in _TYPES}
    issues.add("review", "byzantine_hp",
               "拜占庭城镇中心和房屋按黑暗时代 +10% 上限保留录像生命。升代按 +20/30/40% 近似，其他建筑未校准")
    return (dict(effectiveRules=adjusted.fingerprint),
            {s["id"]: caps for s in slots if s["civ"] == _CIV})


def resolve(doc, slots, base):
    # Old libraries keep their original identities and behavior until re-import.
    if "effectiveRules" not in doc:
        return base
    original = doc["scenario"]["slots"]
    if (doc["rules"] != base.fingerprint or [s["civ"] for s in slots] != [s["civ"] for s in original]
            or not _eligible(doc["source"], slots, base)):
        raise ValueError("地图的建筑生命修正与版本、原席位或转换档不符")
    active = _adjusted(base)
    if doc["effectiveRules"] != active.fingerprint:
        raise ValueError("地图的建筑生命修正规则已变化，请重新导入")
    return active


def panel_modifiers(active):
    """Only public definitions. No current research, health or opposing pieces."""
    from ..studio.weapons import modifiers
    return {_CIV: modifiers(active)["civs"][_CIV]}


def bind_catalog(package, base, active):
    """Keep the validated DE ID tables, without changing the registered AI."""
    if active is base or getattr(package, "catalog", None) is None:
        return package
    if package.catalog.rules is not base:
        raise ValueError("地图 AI 的对象索引与原转换档不符")
    catalog = copy(package.catalog)
    catalog.rules = active
    return replace(package, catalog=catalog)
