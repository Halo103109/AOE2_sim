"""Derive only scenario symbols justified by a public roster and match settings."""
from __future__ import annotations

from collections import Counter
import re

from .host_catalog import CONSTANTS
from .host_loader import load
from .host_map import declared
from .language import ScriptError

_AGERS = ("dark", "feudal", "castle", "imperial")
_CIV = {
    "britons": "briton", "franks": "frankish", "goths": "gothic", "teutons": "teutonic",
    "byzantines": "byzantine", "persians": "persian", "saracens": "saracen", "turks": "turkish",
    "vikings": "viking", "mongols": "mongol", "celts": "celtic", "aztecs": "aztec",
    "mayans": "mayan", "huns": "hun", "koreans": "korean", "italians": "italian",
    "incas": "incan", "magyars": "magyar", "slavs": "slavic", "ethiopians": "ethiopian",
    "malians": "malian",
}
_MANAGED = re.compile(
    r"up-(?:player-\d+|\d+-player-(?:game|team)|ally-in-game|multiple-enemies|team-disadvantage|"
    r"human-in-game|(?:human|computer)-(?:ally|enemy)|[a-z0-9-]+-civ-(?:ally|enemy))|"
    r"population-cap-(?:\d+|extended)|"
    r"(?:dark|feudal|castle|imperial|post-imperial)-age-start")
_MONO = (r"difficulty-.+", r".+-resources-start", r"(?:standard-victory|conquest)")


# Only these tokens are levels. In particular, 'standard' by itself is a
# game-mode constant. The Standard lobby level is DIFFICULTY-EASY.
LEVELS = {name: CONSTANTS[name] for name in ("extreme", "hardest", "hard", "moderate", "easy", "easiest")}


def difficulty(defines):
    """Read the same seat-local load symbol from either PER or XS."""
    selected = [key[11:] for key in defines if key.startswith("difficulty-")]
    if not selected:
        raise ScriptError("missing difficulty define")
    if len(selected) != 1 or selected[0] not in LEVELS:
        raise ScriptError("invalid or ambiguous difficulty define")
    return LEVELS[selected[0]]


def civ_name(name):
    return _CIV.get(name.lower(), name.lower())


def symbols(config, owner, *, humans=(), numbers=None, civ="", defines=()):
    """Sim owners are 1..N. numbers maps PER player numbers to sim owners."""
    if isinstance(defines, str):
        raise ScriptError("expected individual scenario defines")
    by_owner = dict(enumerate(config.teams, 1))
    people = frozenset(humans)
    if (type(owner) is not int or owner not in by_owner or not people <= by_owner.keys()
            or any(type(p) is not int for p in people) or owner in people):
        raise ScriptError("unknown roster or a human-controlled script seat")
    if numbers is None:
        numbers = {p: p for p in by_owner}
    if (len(numbers) != len(by_owner) or set(numbers.values()) != by_owner.keys()
            or any(type(n) is not int or n < 1 for n in numbers)
            or any(type(p) is not int for p in numbers.values())):
        raise ScriptError("player numbers must map one to one")
    seat = next(n for n, p in numbers.items() if p == owner)
    groups = {p: ("solo", p) if t is None else ("team", t) for p, t in by_owner.items()}
    sizes = Counter(groups.values())
    own = groups[owner]
    allies = {p for p, g in groups.items() if g == own and p != owner}
    enemies = by_owner.keys() - allies - {owner}
    age = config.ages[owner-1] if config.ages else 1
    if not 1 <= age <= len(_AGERS):
        raise ScriptError("unsupported starting age")
    result = {"de-available", "de-game-age2", "up-available", f"up-player-{seat}",
              f"up-{len(by_owner)}-player-game", f"up-{sizes[own]}-player-team",
              f"population-cap-{config.cap}", _AGERS[age-1]+"-age-start"}
    if config.cap > 200:
        result.add("population-cap-extended")
    if allies:
        result.add("up-ally-in-game")
    if len(enemies) > 1:
        result.add("up-multiple-enemies")
    if any(sizes[g] > sizes[own] for g in sizes if g != own):
        result.add("up-team-disadvantage")
    if people:
        result.add("up-human-in-game")
    for kind, group in (("ally", allies), ("enemy", enemies)):
        if group & people:
            result.add("up-human-"+kind)
        if group - people:
            result.add("up-computer-"+kind)
        for p in group:
            if config.civs and config.civs[p-1]:
                result.add(f"up-{civ_name(config.civs[p-1])}-civ-{kind}")
    faction = config.civs[owner-1] if config.civs else ""
    if civ and faction and civ_name(civ) != civ_name(faction):
        raise ScriptError("civilization differs from match")
    label = civ_name(civ or faction)
    if label:
        result.add(label+"-civ")
    for name in defines:
        if not isinstance(name, str):
            raise ScriptError("invalid scenario define")
        name = name.lower()
        if ((_MANAGED.fullmatch(name) or label and name.endswith("-civ"))
                and name not in result):
            field = "population cap" if name.startswith("population-cap-") else "define"
            raise ScriptError(f"{field} contradicts match: {name}")
        result.add(name)
    if any(sum(bool(re.fullmatch(pattern, s)) for s in result) > 1 for pattern in _MONO):
        raise ScriptError("conflicting scenario defines")
    frozen = frozenset(result)
    if any(name.startswith("difficulty-") for name in frozen):
        difficulty(frozen)
    declared(frozen)
    return frozen


def load_for_match(source, entry, config, owner, *, per_root="", xs_root="", **options):
    """Bind conditions before loading, since a controller cannot change expanded code."""
    return load(source, entry, per_root=per_root, xs_root=xs_root,
                defines=symbols(config, owner, **options))
