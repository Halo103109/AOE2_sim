"""Combat facts for Studio: declared values, seat modifiers and what the engine does with them.

Everything is read from the supplied rules and from the parsed mechanics modules that the
World itself uses. Nothing is looked up by unit name, inferred from a label or written back.

``describe`` is public configuration, sent once with the catalog. ``effective`` reports the
differences that civilization and research made in a running world. It only covers rows that
the caller's view already shows as its own units, so a single seat learns nothing new.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict

from ..battlefield import _direct_hit
from ..civilizations import affected
from ..systems import Systems

# Spec attributes that decide a fight. Distances in tiles, durations in seconds.
FIELDS = ("hp", "attack", "armor", "shield", "speed", "sight", "reach", "minimum", "reload",
          "windup", "projectile", "accuracy", "shots", "garrison", "pierce", "bonus", "attacks",
          "armors")
# Public rule files of this repository, by content. They are illustrations, not a conversion.
BUNDLED = {
    "f78108ffa1e8861df764187050b287775558f6647a0fa1d6cd5e5069215e2fd4": "内置参考参数",
    "24ddde3f958eca968e93975b2f2f37be3dfd255d7c7562459f721c00cb6d9583": "内置扩展示例",
}
# Neither the rules schema nor sim.combat has an input for these. The page lists them as unknown.
UNMODELLED = ("充能攻击与闪避", "无视护甲的攻击", "爆炸攻击等级与受爆等级", "攻击类别的官方名称")


def _plain(value):
    return [list(row) if isinstance(row, tuple) else row for row in value] if isinstance(value, tuple) else value


def values(spec):
    return {key: _plain(getattr(spec, key)) for key in FIELDS}


def changes(base, spec):
    """Attributes of ``spec`` that differ from ``base``, in JSON form."""
    if base is spec:
        return {}
    return {key: _plain(getattr(spec, key)) for key in FIELDS if getattr(spec, key) != getattr(base, key)}


def _burst(cfg):
    # A null attack is the weapon's own definition. A number replaces it and drops bonuses.
    return dict(source=cfg.source, interrupt=cfg.interrupt,
                segments=[dict(at=float(s.at), shots=s.shots, attack=s.attack) for s in cfg.segments])


def _volley(cfg):
    base, every, extra, weights, anonymous = cfg
    return dict(base=base, every=every, maxExtra=extra, weights=weights, anonymous=anonymous)


def _weapon(spec, systems):
    """Module settings the engine consults when this kind fires. None: module or entry absent.

    Like ``combat.shoot``, this depends on ``spec.projectile``: research can turn a weapon that
    hits at once into a missile. Pass the seat's own spec to describe a running game.
    """
    field = systems and systems.battlefield
    flying = systems and systems.projectiles and spec.projectile
    missile = systems.projectiles.weapon(spec.name) if flying else None
    if missile:
        entry = "weapon" if spec.name in systems.projectiles.weapons else "default"
        missile = dict(asdict(missile), source=entry)
    volley = systems and systems.volley and systems.volley.weapons.get(spec.name)
    burst = systems and systems.bursts and systems.bursts.weapons.get(spec.name)
    blast = field.weapons.get(spec.name) if field else None
    return dict(blast=dict(asdict(blast), target_groups=list(blast.target_groups)) if blast else None,
                missile=missile or None,
                volley=_volley(volley) if volley else None, burst=_burst(burst) if burst else None)


def _effects(items, rules):
    """Declared modifiers of combat attributes, with their targets resolved to unit kinds."""
    rows = []
    for item in items:
        add = {k: v for k, v in item.add if k in FIELDS}
        multiply = {k: v for k, v in item.multiply if k in FIELDS}
        kinds = [k for k in affected(item, rules.types, rules.techs) if k in rules.types]
        if kinds and (add or multiply):
            rows.append(dict(kinds=kinds, add=add, multiply=multiply))
    return rows


def modifiers(rules):
    """What each civilization and technology declares. The engine applies them in research order."""
    techs, civs = {}, {}
    for name, tech in sorted(rules.techs.items()):
        rows = []
        kinds = sorted(k for k, s in rules.types.items() if s.group in tech.groups or k in tech.groups)
        if kinds and tech.changes:
            rows.append(dict(kinds=kinds, add=dict(tech.changes), multiply={}))
        rows += _effects(tech.effects, rules)
        if rows or tech.upgrades or tech.new_age:
            techs[name] = dict(age=tech.new_age, effects=rows, upgrades=[list(p) for p in tech.upgrades])
    for name, civ in sorted(rules.civilizations.items()):
        research = {tech: rows for tech, items in civ.on_research if (rows := _effects(items, rules))}
        rows = _effects(civ.effects, rules)
        if rows or research:
            civs[name] = dict(effects=rows, research=research)
    return dict(techs=techs, civs=civs)


def describe(rules, settings):
    """``(rows by unit kind, shared section)`` for one pair of rules and mechanics settings."""
    systems = Systems.create(settings)
    field = systems and systems.battlefield
    lift = field.elevation if field and field.elevation and field.elevation.active else None
    auras = systems.auras.settings()["effects"] if systems and systems.auras else []
    rows = {kind: dict(values(spec), weapon=_weapon(spec, systems)) for kind, spec in rules.types.items()}
    return rows, dict(
        demo=BUNDLED.get(rules.fingerprint, ""), calibrated=False, unmodelled=list(UNMODELLED),
        elevation=asdict(lift) if lift else None, auras=auras, modifiers=modifiers(rules))


def effective(world, units):
    """``{seat: {kind: changed attributes}}`` for the own units among these view rows.

    ``weapon`` is added when research gave the kind a projectile or took it away, because the
    engine then resolves its shots by other rules than the catalog states.
    """
    result = {}
    for item in units:
        if "maxHp" not in item:
            continue  # A contact: neither its research nor its civilization is public here.
        seat, kind = item["owner"], item["kind"]
        kinds = result.setdefault(seat, {})
        if kind not in kinds:
            base, spec = world.rules.types[kind], world.players[int(seat)].types[kind]
            kinds[kind] = row = changes(base, spec)
            if bool(base.projectile) != bool(spec.projectile):
                row["weapon"] = _weapon(spec, world.systems)
    return {seat: rows for seat, kinds in result.items() if (rows := {k: v for k, v in kinds.items() if v})}


def auras(world):
    """Aura changes per ``(owner, Own.id)`` at this instant, for the referee only.

    An aura can reveal a source that the affected seat cannot see. Reads a fresh snapshot
    instead of ``World.spec``, which would fill the engine's cache.
    """
    module = world.systems.auras if world.systems is not None else None
    if not module:
        return {}
    out = {}
    for uid, spec in module.snapshot(world).items():
        u = world.units[uid]
        if diff := changes(world.players[u.owner].types[u.kind], spec):
            out[u.owner, u.id] = diff
    return out


@contextmanager
def explosions(world):
    """Collect what area weapons really did during one ``World.step``, for the referee only.

    The engine asks ``Battlefield.splash`` once per arriving shot, moving missile or not. This
    listens to those calls while the step runs and changes neither arguments nor results. The
    yielded list ends up with one row per arrival: ``Projectiles.impacts`` of the tick, extended
    for area weapons by ``source``, ``kind`` and ``exploded``, then all other area shots.
    ``exploded`` is False when a miss set nothing off (``on_miss: none``).
    """
    rows, field = [], world.battlefield
    missiles = world.systems.projectiles if world.systems is not None else None
    if field is None or not field.weapons:
        yield rows
        if missiles:
            rows.extend(map(dict, missiles.impacts))
        return
    original, details, others = field.splash, {}, []

    def splash(w, shot, **options):
        extras = original(w, shot, **options)
        weapon = field.weapons.get(shot.kind)
        if weapon:
            row = dict(source=f"u{shot.source}", kind=shot.kind,
                       exploded=shot.damage > 0 or weapon.on_miss == "splash")
            if "position" in options:  # Projectiles._impact records this arrival right after.
                details[len(missiles.impacts)] = row
            else:
                result = "hit" if _direct_hit(w, shot) else "indirect" if extras else "miss"
                others.append(dict(point=shot.aim, owner=shot.owner, result=result,
                                   radius=weapon.radius, **row))
        return extras

    field.splash = splash
    try:
        yield rows
    finally:
        del field.splash
    if missiles:
        rows.extend(dict(hit, **details.get(i, {})) for i, hit in enumerate(missiles.impacts))
    rows.extend(others)
