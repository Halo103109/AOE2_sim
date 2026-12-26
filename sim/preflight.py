"""Standalone preflight check for custom sim.rules.v1 and sim.openings.v1 files."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from math import isfinite
import os
from pathlib import Path

from . import match, wildlife as wildlife_mod
from .economy import audit
from .model import Order
from .progression import progression_enabled
from .rules import RESOURCES, Rules, cost, digest, integer
from .session.codec import Limits
from .session.factory import _budget_match, _budget_rules
from .systems import Systems

SCHEMA = "sim.preflight.v1"
TERRAINS = match.TERRAINS
DEFAULT_INTERVAL = 3
DEFAULT_HZ = 2
DEFAULT_SPACING = 36
DEFAULT_CAP = 100

_REQUIRED_BOOK_KEYS = (
    "schema",
    "base",
    "worker",
    "house",
    "port",
    "fisher",
    "field",
    "depots",
    "start",
    "sites",
    "labor",
    "develop",
    "upgrades",
    "tactics",
    "stock",
    "default",
    "plans",
)

__all__ = ["SCHEMA", "preflight", "main"]


def _sanitize(text: str, paths: tuple[Path, ...] = ()) -> str:
    """Remove caller file paths from public diagnostic strings."""
    cleaned = str(text)
    candidates: list[str] = []
    for path in paths:
        variants = [str(path), os.path.abspath(str(path))]
        try:
            resolved = path.resolve()
            variants.append(str(resolved))
            if len(str(resolved.parent)) > 1:
                variants.append(str(resolved.parent))
        except OSError:
            pass
        if str(path.parent) != "." and len(str(path.parent)) > 1:
            variants.append(str(path.parent))
        for raw in variants:
            if raw and raw not in candidates:
                candidates.append(raw)
    for token in sorted(candidates, key=len, reverse=True):
        cleaned = cleaned.replace(token, "<path>")
    return cleaned


def _require_path(source, label: str, limits: Limits) -> Path:
    if isinstance(source, Path):
        raw = str(source)
        path = source
    elif isinstance(source, str):
        raw = source
        path = Path(source)
    else:
        raise ValueError(f"{label} path must be a non-empty file path")
    if not raw or not raw.strip():
        raise ValueError(f"{label} path must be a non-empty file path")
    try:
        exists = path.exists()
    except OSError:
        raise OSError(f"cannot access {label}") from None
    if not exists:
        raise FileNotFoundError(f"{label} not found")
    if not path.is_file():
        raise ValueError(f"{label} must be a regular file")
    try:
        size = path.stat().st_size
    except OSError:
        raise OSError(f"cannot read {label}") from None
    if size > limits.bytes:
        raise ValueError(f"{label} exceeds byte budget")
    return path


def _load_rules(source, limits: Limits) -> tuple[Rules, tuple[Path, ...]]:
    if isinstance(source, Rules):
        return source, ()
    path = _require_path(source, "rules file", limits)
    try:
        return Rules.load(path), (path,)
    except UnicodeDecodeError:
        raise ValueError("rules file is not valid UTF-8") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid rules JSON at line {exc.lineno}, column {exc.colno}") from None
    except RecursionError:
        raise ValueError("rules JSON nesting is too deep") from None
    except OSError:
        raise OSError("cannot read rules file") from None
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"invalid rules: {_sanitize(str(exc), (path,))}") from None


def _load_openings(source, limits: Limits) -> tuple[dict, tuple[Path, ...]]:
    if isinstance(source, dict):
        book = match.openings(deepcopy(source))
        if not isinstance(book, dict):
            raise ValueError("openings must be a JSON object")
        return book, ()
    path = _require_path(source, "openings file", limits)
    try:
        book = match.openings(path)
    except UnicodeDecodeError:
        raise ValueError("openings file is not valid UTF-8") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid openings JSON at line {exc.lineno}, column {exc.colno}") from None
    except RecursionError:
        raise ValueError("openings JSON nesting is too deep") from None
    except OSError:
        raise OSError("cannot read openings file") from None
    if not isinstance(book, dict):
        raise ValueError("openings must be a JSON object")
    return book, (path,)


def _check_new_output(path: Path | None) -> None:
    if path is None:
        return
    if not str(path).strip():
        raise ValueError("output path must be non-empty")
    if path.exists() or path.is_symlink():
        raise FileExistsError("output file already exists")


def _write_new_json(path: Path, doc: dict) -> None:
    _check_new_output(path)
    payload = json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(payload)
    except FileExistsError:
        raise FileExistsError("output file already exists") from None
    except OSError:
        raise OSError("cannot write output file") from None


def _finite_xy(point, label: str) -> None:
    if (
        not isinstance(point, (list, tuple))
        or len(point) != 2
        or any(type(v) not in (int, float) or not isfinite(v) for v in point)
    ):
        raise ValueError(f"invalid coordinates in {label}")


def _check_fallbacks(rules: Rules, raw) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, dict):
        return ["fallbacks must be a mapping"]
    errors: list[str] = []
    for section in ("types", "depots", "start", "roster"):
        group = raw.get(section)
        if group is None:
            continue
        if not isinstance(group, dict):
            errors.append(f"fallbacks.{section} must be a mapping")
            continue
        for key, target in group.items():
            if target is None or target == "":
                continue
            if isinstance(target, str):
                items = [target]
            elif isinstance(target, (list, tuple)) and all(isinstance(x, str) and x for x in target):
                items = list(target)
            else:
                errors.append(f"fallbacks.{section}.{key} must be a type name or list of type names")
                continue
            missing = sorted({name for name in items if name not in rules.types})
            if missing:
                errors.append(f"fallbacks.{section}.{key} references unknown types: {missing}")
    return errors


def _check_systems_refs(rules: Rules, raw) -> list[str]:
    if raw is None or raw == {}:
        return []
    errors: list[str] = []
    try:
        attached = Systems.create(raw)
    except (ValueError, KeyError, TypeError) as exc:
        return [str(exc)]
    if attached is not None and attached.wildlife is not None:
        try:
            attached.wildlife.verify_rules(rules)
        except (ValueError, TypeError) as exc:
            errors.append(str(exc))

    bf = raw.get("battlefield")
    if isinstance(bf, dict):
        for field in ("weapons", "healers"):
            mapping = bf.get(field)
            if isinstance(mapping, dict):
                missing = sorted(k for k in mapping if k not in rules.types)
                if missing:
                    errors.append(f"systems.battlefield.{field} references unknown types: {missing}")
        healers = bf.get("healers")
        if isinstance(healers, dict):
            for healer, cfg in healers.items():
                if isinstance(cfg, dict) and isinstance(cfg.get("exclude_kinds"), (list, tuple)):
                    missing = sorted(k for k in cfg["exclude_kinds"] if k not in rules.types)
                    if missing:
                        errors.append(
                            f"systems.battlefield.healers.{healer}.exclude_kinds references unknown types: {missing}"
                        )

    ex = raw.get("exchange")
    if isinstance(ex, dict):
        for key in ("market", "dock", "trade_cart", "trade_ship"):
            val = ex.get(key)
            if val is not None and val not in rules.types:
                errors.append(f"systems.exchange.{key} references unknown type {val!r}")

    eg = raw.get("endgame")
    if isinstance(eg, dict):
        wonder = eg.get("wonder")
        if isinstance(wonder, dict) and isinstance(wonder.get("kinds"), list):
            missing = sorted(k for k in wonder["kinds"] if k not in rules.types)
            if missing:
                errors.append(f"systems.endgame.wonder.kinds references unknown types: {missing}")
        alive = eg.get("alive")
        if isinstance(alive, dict):
            if isinstance(alive.get("buildings"), list):
                missing = sorted(k for k in alive["buildings"] if k not in rules.types)
                if missing:
                    errors.append(f"systems.endgame.alive.buildings references unknown types: {missing}")
            if isinstance(alive.get("units"), list):
                groups = {spec.group for spec in rules.types.values()}
                missing = sorted(k for k in alive["units"] if k not in rules.types and k not in groups)
                if missing:
                    errors.append(f"systems.endgame.alive.units references unknown types/groups: {missing}")

    hv = raw.get("harvest")
    if isinstance(hv, dict):
        if isinstance(hv.get("sources"), dict):
            for name, spec in sorted(hv["sources"].items()):
                if not isinstance(spec, dict):
                    continue
                gatherers = spec.get("gatherers")
                if isinstance(gatherers, (list, tuple)):
                    missing = sorted(g for g in gatherers if g not in rules.types)
                    if missing:
                        errors.append(
                            f"systems.harvest.sources.{name}.gatherers references unknown types: {missing}"
                        )
                for field in ("gatherer_multipliers", "gatherer_capacities", "yield_ratios"):
                    mapping = spec.get(field)
                    if isinstance(mapping, dict):
                        missing = sorted(g for g in mapping if g not in rules.types)
                        if missing:
                            errors.append(
                                f"systems.harvest.sources.{name}.{field} references unknown types: {missing}"
                            )
                worker_effects = spec.get("worker_effects")
                if isinstance(worker_effects, dict):
                    missing_workers = sorted(g for g in worker_effects if g not in rules.types)
                    if missing_workers:
                        errors.append(
                            f"systems.harvest.sources.{name}.worker_effects references unknown types: {missing_workers}"
                        )
                    for worker, fx in sorted(worker_effects.items()):
                        if not isinstance(fx, dict):
                            continue
                        civs_fx = fx.get("civilizations")
                        if isinstance(civs_fx, dict):
                            missing_civs = sorted(c for c in civs_fx if c not in rules.civilizations)
                            if missing_civs:
                                errors.append(
                                    f"systems.harvest.sources.{name}.worker_effects.{worker}.civilizations "
                                    f"references unknown civilizations: {missing_civs}"
                                )
                        techs_fx = fx.get("technologies")
                        if isinstance(techs_fx, dict):
                            missing_techs = sorted(t for t in techs_fx if t not in rules.techs)
                            if missing_techs:
                                errors.append(
                                    f"systems.harvest.sources.{name}.worker_effects.{worker}.technologies "
                                    f"references unknown technologies: {missing_techs}"
                                )
                growth = spec.get("growth")
                if isinstance(growth, dict):
                    growth_civs = growth.get("civilizations")
                    if isinstance(growth_civs, dict):
                        missing_civs = sorted(c for c in growth_civs if c not in rules.civilizations)
                        if missing_civs:
                            errors.append(
                                f"systems.harvest.sources.{name}.growth.civilizations "
                                f"references unknown civilizations: {missing_civs}"
                            )
        farm_sources = hv.get("farm_sources")
        if isinstance(farm_sources, dict):
            missing = sorted(k for k in farm_sources if k not in rules.supplies)
            if missing:
                errors.append(f"systems.harvest.farm_sources references non-supply types: {missing}")

    obj = raw.get("objectives")
    if isinstance(obj, dict):
        site_rules = obj.get("site_rules")
        if isinstance(site_rules, dict) and isinstance(site_rules.get("unit_kinds"), (list, tuple)):
            missing = sorted(k for k in site_rules["unit_kinds"] if k not in rules.types)
            if missing:
                errors.append(f"systems.objectives.site_rules.unit_kinds references unknown types: {missing}")
        relic_rules = obj.get("relic_rules")
        if isinstance(relic_rules, dict):
            for field in ("carriers", "depositories"):
                vals = relic_rules.get(field)
                if isinstance(vals, (list, tuple)):
                    missing = sorted(k for k in vals if k not in rules.types)
                    if missing:
                        errors.append(
                            f"systems.objectives.relic_rules.{field} references unknown types: {missing}"
                        )
    return errors


def _validate_cross_refs(rules: Rules, book: dict) -> list[str]:
    """Validate opening schema and cross-file references against rules."""
    errors: list[str] = []
    if book.get("schema") != "sim.openings.v1":
        return ["expected sim.openings.v1"]
    missing_keys = [k for k in _REQUIRED_BOOK_KEYS if k not in book]
    if missing_keys:
        return [f"missing required opening fields: {missing_keys}"]
    if not isinstance(book["plans"], dict) or not book["plans"]:
        return ["openings.plans must be a non-empty mapping"]
    if not all(isinstance(k, str) and k and isinstance(v, dict) for k, v in book["plans"].items()):
        return ["openings.plans entries must map non-empty names to objects"]
    if not isinstance(book["default"], str) or book["default"] not in book["plans"]:
        errors.append(f"unknown default strategy {book['default']!r}")
    if not isinstance(book["depots"], dict):
        return [*errors, "openings.depots must be a mapping"]
    if not isinstance(book["tactics"], dict):
        return [*errors, "openings.tactics must be a mapping"]
    for key in ("start", "sites", "labor", "develop", "upgrades"):
        if not isinstance(book[key], list):
            return [*errors, f"openings.{key} must be a list"]

    try:
        cost(book["stock"])
    except ValueError as exc:
        errors.append(f"invalid opening stock: {exc}")

    for row in book["start"]:
        if not isinstance(row, (list, tuple)) or len(row) != 3 or not isinstance(row[0], str):
            errors.append("each opening start entry must be [type, dx, dy]")
            break
        try:
            _finite_xy(row[1:3], "start")
        except ValueError as exc:
            errors.append(str(exc))
            break

    for row in book["sites"]:
        if not isinstance(row, (list, tuple)) or len(row) not in (4, 5):
            errors.append("each opening site must be [resource, dx, dy, amount[, medium]]")
            break
        kind, dx, dy, amount, *media = row
        medium = media[0] if media else "land"
        if kind not in RESOURCES or medium not in ("land", "water"):
            errors.append(f"invalid opening site resource or medium: {kind!r}/{medium!r}")
            break
        try:
            _finite_xy((dx, dy), "sites")
            integer(amount, 1)
        except ValueError as exc:
            errors.append(f"invalid opening site: {exc}")
            break

    try:
        match._validate(book, rules, list(book["plans"]))
    except (ValueError, KeyError, TypeError) as exc:
        errors.append(str(exc))

    try:
        progression_enabled(rules, book, "")
    except ValueError as exc:
        errors.append(str(exc))

    crossing = book.get("crossing")
    if crossing is not None:
        if not isinstance(crossing, dict):
            errors.append("openings.crossing must be a mapping")
        else:
            if "enabled" in crossing and type(crossing["enabled"]) is not bool:
                errors.append("openings.crossing.enabled must be boolean")
            if "carrier" in crossing:
                carrier = crossing["carrier"]
                if not isinstance(carrier, str) or not carrier or carrier not in rules.types:
                    errors.append(f"openings.crossing.carrier references unknown type {carrier!r}")

    # Role compatibility against base rules.types (only when referenced types exist).
    types = rules.types
    for key in ("base", "house", "field"):
        name = book[key]
        if name in types and (not types[name].footprint or types[name].medium != "land"):
            errors.append(f"opening {key} {name!r} must be a land building")
    worker = book["worker"]
    if worker in types:
        spec = types[worker]
        if spec.footprint or spec.medium != "land" or not spec.gathers:
            errors.append(f"opening worker {worker!r} must be a mobile land gatherer")
    port = book["port"]
    if port in types and (not types[port].footprint or types[port].medium != "water"):
        errors.append(f"opening port {port!r} must be a water building")
    fisher = book["fisher"]
    if fisher in types and (types[fisher].footprint or types[fisher].medium != "water"):
        errors.append(f"opening fisher {fisher!r} must be a mobile water unit")
    for res, depot in book["depots"].items():
        if res in RESOURCES and depot in types:
            spec = types[depot]
            if not spec.footprint or spec.medium != "land" or res not in spec.accepts:
                errors.append(f"opening depot {depot!r} cannot accept {res!r} on land")

    errors.extend(_check_fallbacks(rules, book.get("fallbacks")))
    errors.extend(_check_systems_refs(rules, book.get("systems")))
    raw_sys = book.get("systems")
    if isinstance(raw_sys, dict) and "wildlife" in raw_sys:
        try:
            wildlife_mod.verify_opening(book, rules)
        except (ValueError, KeyError, TypeError) as exc:
            msg = str(exc)
            if msg not in errors:
                errors.append(msg)
    if "wildlife" in book and book["wildlife"] is not None:
        if not isinstance(raw_sys, dict) or "wildlife" not in raw_sys:
            errors.append("openings.wildlife requires systems.wildlife")
        else:
            try:
                attached = Systems.create(raw_sys)
                if attached is not None and attached.wildlife is not None:
                    wildlife_mod._groups(book["wildlife"], attached.wildlife.species)
            except (ValueError, KeyError, TypeError) as exc:
                msg = str(exc)
                if msg not in errors:
                    errors.append(msg)
    return errors


def _structurally_runnable(book: dict) -> bool:
    return (
        book.get("schema") == "sim.openings.v1"
        and all(k in book for k in _REQUIRED_BOOK_KEYS)
        and isinstance(book.get("plans"), dict)
        and bool(book["plans"])
        and all(isinstance(k, str) and k and isinstance(v, dict) for k, v in book["plans"].items())
        and isinstance(book.get("depots"), dict)
        and isinstance(book.get("tactics"), dict)
        and all(isinstance(book.get(k), list) for k in ("start", "sites", "labor", "develop", "upgrades"))
    )


def _plan_checks(rules: Rules, book: dict) -> tuple[list[str], list[str], list[tuple[str, str, tuple[str, str]]]]:
    civs = sorted(rules.civilizations) if rules.civilizations else [""]
    default = book.get("default")
    plans = (
        [default, *sorted(k for k in book["plans"] if k != default)]
        if isinstance(default, str) and default in book["plans"]
        else sorted(book["plans"])
    )
    pairs_per_civ = max(len(TERRAINS), (len(plans) + 1) // 2)
    schedule: list[tuple[str, str, tuple[str, str]]] = []
    for civ in civs:
        for idx in range(pairs_per_civ):
            terrain = TERRAINS[idx % len(TERRAINS)]
            p1 = plans[(2 * idx) % len(plans)]
            p2 = plans[(2 * idx + 1) % len(plans)]
            schedule.append((civ, terrain, (p1, p2)))
    return civs, plans, schedule


def _can_gather_node(w, player, unit_kind: str, node) -> bool:
    spec = player.types.get(unit_kind)
    if spec is None or unit_kind in player.disabled or unit_kind in player.aliases or spec.footprint:
        return False
    if node.kind not in spec.gathers:
        return False
    harvest = w.harvest
    if harvest is not None and harvest.source(node.id) is not None:
        src = harvest.sources[harvest.source(node.id)]
        if node.kind not in src.kinds or node.medium != src.medium:
            return False
        if src.gatherers is not None:
            return unit_kind in src.gatherers
    return node.medium == spec.medium


def _check_seat(w, seat: int, bot, terrain: str) -> None:
    p = w.players[seat]
    sb = bot.book
    civ_tag = f"civ {p.slot.civ!r}" if p.slot.civ else "default profile"

    base = sb["base"]
    base_spec = p.types.get(base)
    if not base_spec or base in p.disabled or base in p.aliases or not base_spec.footprint or base_spec.medium != "land":
        raise ValueError(f"{civ_tag}: no enabled land base building ({base!r})")

    worker = sb["worker"]
    worker_spec = p.types.get(worker)
    if (
        not worker_spec
        or worker in p.disabled
        or worker in p.aliases
        or worker_spec.footprint
        or worker_spec.medium != "land"
        or not worker_spec.gathers
    ):
        raise ValueError(f"{civ_tag}: worker {worker!r} is disabled or cannot gather on land")

    faction = w.rules.civilizations.get(p.slot.civ) if p.slot.civ else None
    free_housing = bool(faction and faction.free_housing)
    if not free_housing:
        house = sb["house"]
        house_spec = p.types.get(house)
        if (
            not house_spec
            or house in p.disabled
            or house in p.aliases
            or not house_spec.footprint
            or house_spec.medium != "land"
            or house_spec.housing <= 0
        ):
            raise ValueError(f"{civ_tag}: no enabled housing building ({house!r})")
        if house_spec.age > p.age and p.limit < min(p.slot.cap, bot.config["workers"][0]):
            raise ValueError(f"{civ_tag}: housing building {house!r} is locked at age {p.age}")

    for res, depot in sb["depots"].items():
        dspec = p.types.get(depot)
        if (
            not dspec
            or depot in p.disabled
            or depot in p.aliases
            or not dspec.footprint
            or dspec.medium != "land"
            or res not in dspec.accepts
        ):
            raise ValueError(f"{civ_tag}: depot {depot!r} cannot accept {res!r}")

    # Active resources in opening labor weights must be gatherable and deliverable.
    all_labor_kinds = [
        res
        for idx, res in enumerate(RESOURCES)
        if any(row[idx] > 0 for row in sb["labor"])
    ]
    age1_kinds = [res for res, weight in zip(RESOURCES, sb["labor"][0]) if weight > 0]
    for res in all_labor_kinds:
        if res not in worker_spec.gathers:
            raise ValueError(f"{civ_tag}: worker {worker!r} cannot gather active resource {res!r}")
        depot = sb["depots"].get(res)
        accepted = (res in base_spec.accepts) or (
            depot is not None
            and depot not in p.disabled
            and depot not in p.aliases
            and res in p.types[depot].accepts
        )
        if not accepted:
            raise ValueError(f"{civ_tag}: no enabled drop-off building accepts {res!r}")

    # Opening land resource nodes and harvest source gatherer compatibility.
    land_nodes = [n for n in w.nodes.values() if n.medium == "land" and not n.farm and n.amount > 0]
    for res in age1_kinds:
        matching = [n for n in land_nodes if n.kind == res]
        if not matching:
            raise ValueError(f"{civ_tag}: no opening land {res!r} resource available")
        if not any(_can_gather_node(w, p, worker, n) for n in matching):
            raise ValueError(f"{civ_tag}: worker {worker!r} cannot gather any opening {res!r} site")
    if w.harvest is not None:
        for node in land_nodes:
            src_name = w.harvest.source(node.id)
            if src_name is not None and node.kind in worker_spec.gathers and not _can_gather_node(w, p, worker, node):
                raise ValueError(
                    f"{civ_tag}: worker {worker!r} is incompatible with harvest source {src_name!r}"
                )
        field = sb["field"]
        farm_source = w.harvest.farm_sources.get(field)
        if farm_source is not None:
            src = w.harvest.sources[farm_source]
            if src.gatherers is not None and worker not in src.gatherers:
                raise ValueError(
                    f"{civ_tag}: worker {worker!r} is incompatible with farm source {farm_source!r}"
                )

    # Naval fishing and island crossing checks when water is present.
    wants_fish = bot.config["fish"] > 0 or any(cfg["fish"] > 0 for cfg in sb["plans"].values())
    if terrain != "open" and wants_fish:
        port = sb["port"]
        port_spec = p.types.get(port)
        if not port_spec or port in p.disabled or port in p.aliases or not port_spec.footprint or port_spec.medium != "water":
            raise ValueError(f"{civ_tag}: port {port!r} is unavailable for fishing")
        fisher = sb["fisher"]
        fisher_spec = p.types.get(fisher)
        if (
            not fisher_spec
            or fisher in p.disabled
            or fisher in p.aliases
            or fisher_spec.footprint
            or fisher_spec.medium != "water"
            or "food" not in fisher_spec.gathers
        ):
            raise ValueError(f"{civ_tag}: fisher {fisher!r} cannot gather water food")
        water_food = [n for n in w.nodes.values() if n.medium == "water" and n.kind == "food" and n.amount > 0]
        if water_food and not any(_can_gather_node(w, p, fisher, n) for n in water_food):
            raise ValueError(f"{civ_tag}: fisher {fisher!r} cannot gather any water food site")
        if w.harvest is not None:
            for node in water_food:
                src_name = w.harvest.source(node.id)
                if src_name is not None and not _can_gather_node(w, p, fisher, node):
                    raise ValueError(
                        f"{civ_tag}: fisher {fisher!r} is incompatible with harvest source {src_name!r}"
                    )

    if terrain == "islands" and getattr(bot, "enabled", False):
        port = sb["port"]
        ferry = bot.ferry
        if port in p.disabled or port in p.aliases:
            raise ValueError(f"{civ_tag}: island port {port!r} is disabled")
        if ferry in p.disabled or ferry in p.aliases:
            raise ValueError(f"{civ_tag}: island carrier {ferry!r} is disabled")


def _run_check(
    rules: Rules,
    book: dict,
    civ: str,
    terrain: str,
    strategies: tuple[str, str],
    *,
    seed: int,
    limits: Limits,
    paths: tuple[Path, ...],
) -> dict:
    entry = {
        "civ": civ,
        "terrain": terrain,
        "strategies": list(strategies),
        "ok": False,
        "ticks": 0,
        "orders": [],
        "reason": "",
    }
    try:
        cfg = match.Match(
            teams=(None, None),
            strategies=strategies,
            terrain=terrain,
            spacing=DEFAULT_SPACING,
            limit_s=DEFAULT_INTERVAL,
            hz=DEFAULT_HZ,
            interval=DEFAULT_INTERVAL,
            cap=DEFAULT_CAP,
            civs=(civ, civ) if civ else (),
        )
        _budget_match(cfg, book, limits)
        w, bots = match.setup(cfg, seed=seed, rules=rules, book=book, trace=False)
        for seat in sorted(bots):
            _check_seat(w, seat, bots[seat], terrain)
        views = {seat: w.observe(seat) for seat in sorted(bots)}
        actions = {}
        order_counts: list[int] = []
        for seat, view in views.items():
            batch = tuple(bots[seat](view))
            for order in batch:
                if not isinstance(order, Order):
                    raise TypeError(f"seat {seat} controller returned non-Order")
            actions[seat] = batch
            order_counts.append(len(batch))
        target_s = min(w.ticks(cfg.interval), w.limit) / w.hz
        receipts = w.advance(actions, until=target_s)
        rejected = [(owner, reason) for owner, _, reason in receipts if reason]
        if rejected:
            owner, reason = rejected[0]
            raise ValueError(f"seat {owner} order rejected: {reason}")
        audit(w)
        if w.systems is not None:
            w.systems.audit(w)
        entry["ok"] = True
        entry["ticks"] = w.tick
        entry["orders"] = order_counts
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, AssertionError) as exc:
        entry["reason"] = _sanitize(str(exc), paths)
    return entry


def preflight(
    rules,
    openings,
    *,
    wildlife=None,
    require_verified_wildlife: bool = False,
    seed: int = 0,
    limits: Limits | None = None,
) -> dict:
    """Validate a rules profile against an opening book via bounded real match startup."""
    seed = integer(seed, 0)
    if type(require_verified_wildlife) is not bool:
        raise TypeError("require_verified_wildlife must be a boolean")
    limits = limits or Limits()
    if not isinstance(limits, Limits):
        raise TypeError("limits must be a Limits instance")
    loaded_rules, r_paths = _load_rules(rules, limits)
    loaded_book, b_paths = _load_openings(openings, limits)
    w_paths: tuple[Path, ...] = ()
    wildlife_meta: dict | None = None
    wildlife_error: str | None = None
    wildlife_mode_names = (*wildlife_mod.DEMO_NAMES, "converted", "release_only")

    if wildlife is not None:
        if isinstance(wildlife, str):
            if not wildlife.strip():
                raise ValueError("wildlife path must be a non-empty file or directory path")
            if wildlife not in wildlife_mode_names:
                w_path = Path(wildlife)
                w_paths = (w_path,)
                if not w_path.exists():
                    raise FileNotFoundError("wildlife source not found")
        elif isinstance(wildlife, Path):
            if not str(wildlife).strip():
                raise ValueError("wildlife path must be a non-empty file or directory path")
            w_paths = (wildlife,)
            if not wildlife.exists():
                raise FileNotFoundError("wildlife source not found")

    paths = (*r_paths, *b_paths, *w_paths)
    if wildlife is not None:
        try:
            resolved = wildlife_mod.resolve(wildlife, rules=loaded_rules)
            derived_book = wildlife_mod.opening(loaded_book, resolved, rules=loaded_rules)
            wcfg = derived_book["systems"]["wildlife"]
            prov = wcfg["provenance"]
            ob = prov.get("opening") if isinstance(prov, dict) else None
            release_ver = bool(resolved.verified)
            opening_ver = bool(release_ver and isinstance(ob, dict) and ob.get("verified") is True)
            actual_mode = (
                "converted"
                if opening_ver
                else ("release_only" if release_ver else ("illustrative" if prov["kind"] == "illustrative" else "file"))
            )
            wildlife_meta = {
                "ok": True,
                "mode": actual_mode,
                "label": wcfg["label"],
                "kind": prov["kind"],
                "source_kind": resolved.source_kind,
                "verified": opening_ver,
                "release_verified": release_ver,
                "opening_verified": opening_ver,
                "calibrated": False,
                "training_eligible": False,
                "config": digest(wcfg),
                "opening_digest": digest(derived_book),
                "rules_sha256": prov.get("rules_sha256"),
            }
            if resolved.release is not None:
                wildlife_meta["build"] = resolved.release.build
                wildlife_meta["release_sha256"] = resolved.release.release_sha256
                wildlife_meta["wildlife_sha256"] = resolved.release.wildlife_sha256
                wildlife_meta["coverage_sha256"] = resolved.release.coverage_sha256
                wildlife_meta["rms_reference_audit"] = resolved.release.rms_reference_audit
            elif isinstance(prov.get("release"), dict):
                rel_bind = prov["release"]
                wildlife_meta["build"] = rel_bind["build"]
                wildlife_meta["release_sha256"] = rel_bind["release_sha256"]
                wildlife_meta["wildlife_sha256"] = rel_bind["wildlife_sha256"]
                wildlife_meta["coverage_sha256"] = rel_bind["coverage_sha256"]
                wildlife_meta["rms_reference_audit"] = rel_bind["rms_reference_audit"]
            if wildlife == "release_only" and require_verified_wildlife:
                raise ValueError("需要完整已核验的野生动物开局，拒绝部分认证的 release_only 模式 (开局未核验)")
            if wildlife == "release_only" and opening_ver:
                raise ValueError("当前野生动物发布档已与当前开局完整核验，请使用 'converted' 模式而非 'release_only' 模式")
            if (wildlife == "converted" or require_verified_wildlife) and not opening_ver:
                if release_ver:
                    raise ValueError(
                        "当前野生动物开局未核验：仅发布档已核验，当前开局未绑定已核验固定开局摘要；"
                        "如需研究运行请显式使用 'release_only' 模式 (开局未核验)"
                    )
                raise ValueError("需要完整已核验的野生动物开局，当前配置未经核验 (开局未核验)")
            loaded_book = derived_book
        except (ValueError, KeyError, TypeError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            wildlife_error = _sanitize(str(exc), paths)
            if wildlife_meta is None:
                wildlife_meta = {
                    "ok": False,
                    "verified": False,
                    "release_verified": False,
                    "opening_verified": False,
                    "calibrated": False,
                    "training_eligible": False,
                    "reason": wildlife_error,
                }
            else:
                wildlife_meta["ok"] = False
                wildlife_meta["reason"] = wildlife_error

    openings_fp = digest(loaded_book)
    _budget_rules(loaded_rules, limits)

    if wildlife_error is not None:
        errors = [wildlife_error]
    else:
        errors = [_sanitize(msg, paths) for msg in _validate_cross_refs(loaded_rules, loaded_book)]
        if (
            wildlife_meta is None
            and isinstance(loaded_book.get("systems"), dict)
            and "wildlife" in loaded_book["systems"]
        ):
            if errors:
                wildlife_meta = {
                    "ok": False,
                    "verified": False,
                    "release_verified": False,
                    "opening_verified": False,
                    "calibrated": False,
                    "training_eligible": False,
                    "reason": errors[0],
                }
            else:
                wcfg = loaded_book["systems"]["wildlife"]
                prov = wcfg["provenance"]
                ob = prov.get("opening") if isinstance(prov, dict) else None
                rel_bind = prov.get("release") if isinstance(prov, dict) else None
                release_ver = bool(
                    prov.get("kind") == "converted" and isinstance(rel_bind, dict) and isinstance(ob, dict)
                )
                opening_ver = bool(release_ver and ob.get("verified") is True)
                actual_mode = (
                    "converted"
                    if opening_ver
                    else ("release_only" if release_ver else ("illustrative" if prov["kind"] == "illustrative" else "file"))
                )
                wildlife_meta = {
                    "ok": True,
                    "mode": actual_mode,
                    "label": wcfg["label"],
                    "kind": prov["kind"],
                    "source_kind": (
                        "release"
                        if release_ver
                        else ("illustrative" if prov["kind"] == "illustrative" else "file")
                    ),
                    "verified": opening_ver,
                    "release_verified": release_ver,
                    "opening_verified": opening_ver,
                    "calibrated": False,
                    "training_eligible": False,
                    "config": digest(wcfg),
                    "opening_digest": openings_fp,
                    "rules_sha256": prov.get("rules_sha256"),
                }
                if release_ver:
                    wildlife_meta["build"] = rel_bind["build"]
                    wildlife_meta["release_sha256"] = rel_bind["release_sha256"]
                    wildlife_meta["wildlife_sha256"] = rel_bind["wildlife_sha256"]
                    wildlife_meta["coverage_sha256"] = rel_bind["coverage_sha256"]
                    wildlife_meta["rms_reference_audit"] = rel_bind["rms_reference_audit"]
                if require_verified_wildlife and not opening_ver:
                    reason = (
                        "需要完整已核验的野生动物开局，拒绝仅发布档已核验的部分认证开局 (开局未核验)"
                        if release_ver
                        else "需要完整已核验的野生动物开局，当前开局未经核验 (开局未核验)"
                    )
                    errors.append(reason)
                    wildlife_meta["ok"] = False
                    wildlife_meta["reason"] = reason
        elif require_verified_wildlife and wildlife_meta is None:
            reason = "需要完整已核验的野生动物开局，但当前开局未启用野生动物 (开局未核验)"
            errors.append(reason)
            wildlife_meta = {
                "ok": False,
                "verified": False,
                "release_verified": False,
                "opening_verified": False,
                "calibrated": False,
                "training_eligible": False,
                "reason": reason,
            }
    civs = sorted(loaded_rules.civilizations) if loaded_rules.civilizations else [""]
    plans: list[str] = []
    checks: list[dict] = []

    if wildlife_error is None and _structurally_runnable(loaded_book):
        civs, plans, schedule = _plan_checks(loaded_rules, loaded_book)
        for civ, terrain, strategies in schedule:
            checks.append(
                _run_check(
                    loaded_rules,
                    loaded_book,
                    civ,
                    terrain,
                    strategies,
                    seed=seed,
                    limits=limits,
                    paths=paths,
                )
            )

    passed = sum(1 for row in checks if row["ok"])
    failed = len(checks) - passed
    ok = (not errors) and bool(checks) and failed == 0
    report = {
        "schema": SCHEMA,
        "ok": ok,
        "rules_label": loaded_rules.label,
        "rules_fingerprint": loaded_rules.fingerprint,
        "openings_fingerprint": openings_fp,
        "civilizations": civs,
        "terrains": list(TERRAINS),
        "plans": plans,
        "errors": errors,
        "checks": checks,
        "summary": {
            "total": len(checks),
            "passed": passed,
            "failed": failed,
            "errors": len(errors),
        },
    }
    if wildlife_meta is not None:
        report["wildlife"] = wildlife_meta
    return report


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="python -m sim.preflight", description=__doc__)
    cli.add_argument("--rules", required=True, help="local sim.rules.v1 JSON file")
    cli.add_argument("--openings", required=True, help="local sim.openings.v1 JSON file")
    cli.add_argument(
        "--wildlife",
        nargs="?",
        const=wildlife_mod.DEMO_FLAG,
        metavar="PROFILE",
        help="optional wildlife profile ('demo'/'illustrative', 'converted', 'release_only', versioned release dir, or JSON)",
    )
    cli.add_argument(
        "--require-verified-wildlife",
        action="store_true",
        help="fail preflight unless wildlife is enabled with both release_verified=true and opening_verified=true",
    )
    cli.add_argument("--output", help="new JSON file for the preflight report")
    return cli


def _cli_path(raw: str | None, label: str) -> Path | None:
    if raw is None:
        return None
    if not raw.strip():
        raise ValueError(f"{label} path must be non-empty")
    return Path(raw)


def main(argv=None) -> None:
    cli = parser()
    args = cli.parse_args(argv)
    w_raw = args.wildlife
    w_path_for_sanitize = (
        Path(w_raw)
        if isinstance(w_raw, str) and w_raw.strip() and w_raw not in (*wildlife_mod.DEMO_NAMES, "converted", "release_only")
        else None
    )
    raw_paths = tuple(p for p in (
        Path(args.rules) if args.rules else None,
        Path(args.openings) if args.openings else None,
        Path(args.output) if args.output else None,
        w_path_for_sanitize,
    ) if p is not None)
    try:
        rules_path = _cli_path(args.rules, "rules file")
        openings_path = _cli_path(args.openings, "openings file")
        output_path = _cli_path(args.output, "output file")
        _check_new_output(output_path)
        report = preflight(
            rules_path,
            openings_path,
            wildlife=w_raw,
            require_verified_wildlife=args.require_verified_wildlife,
        )
        if output_path is not None:
            _write_new_json(output_path, report)
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
        if not report["ok"]:
            raise SystemExit(1)
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError) as exc:
        cli.error(_sanitize(str(exc), raw_paths))


if __name__ == "__main__":
    main()
