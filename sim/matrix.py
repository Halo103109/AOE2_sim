"""Repeatable multi-map, multi-seat paired job planning, execution and accounting."""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path

from . import output as cli_output
from .arena import Arena, Army, TERRAINS as ARENA_TERRAINS
from .batch import run_batch
from .match import Match, TERRAINS as MATCH_TERRAINS, openings
from .rules import Rules, digest, integer, number

GROUP_OUTCOMES = ("win", "draw", "split", "incomplete", "failed", "missing", "unexpected")
JOB_OUTCOMES = ("win", "draw", "timeout", "running", "unsupported", "error", "missing", "unexpected")

_TOP_KEYS = {"schema", "label", "profiles", "seeds", "partitions", "maps", "cases"}
_CASE_COMMON = {"id", "mode", "maps", "profiles", "seeds", "mirrors", "rotations"}
_MATCH_CASE_KEYS = _CASE_COMMON | {
    "teams", "strategies", "civs", "ages", "seats",
    "spacing", "limit_s", "hz", "interval", "cap", "stock",
}
_ARENA_CASE_KEYS = _CASE_COMMON | {
    "left", "right", "distance", "gap", "jitter", "limit_s", "hz", "interval",
}
_MATCH_MAP_KEYS = {"id", "terrain", "partition", "spacing", "limit_s", "hz", "interval", "cap", "stock"}
_ARENA_MAP_KEYS = {"id", "terrain", "partition", "distance", "gap", "jitter", "limit_s", "hz", "interval"}
_MATCH_GEOM_KEYS = ("terrain", "spacing")
_ARENA_GEOM_KEYS = ("terrain", "distance", "gap", "jitter")


def _nonempty(value, kind="name", *, allow_sep=False):
    if not isinstance(value, str) or not value.strip() or (not allow_sep and "::" in value):
        suffix = "" if allow_sep else " without '::'"
        raise ValueError(f"expected a nonempty {kind}{suffix}, got {value!r}")
    return value


def _check_keys(data, allowed, label):
    if not isinstance(data, dict):
        raise ValueError(f"expected an object for {label}")
    unknown = data.keys() - allowed
    if unknown:
        raise ValueError(f"unsupported {label} fields: {sorted(unknown)}")


def _unique_strings(values, label):
    if not isinstance(values, (list, tuple)) or not values:
        raise ValueError(f"expected a nonempty list for {label}")
    out = []
    seen = set()
    for item in values:
        name = _nonempty(item, label)
        if name in seen:
            raise ValueError(f"duplicate {label}: {name!r}")
        seen.add(name)
        out.append(name)
    return out


def _parse_seeds(raw):
    if isinstance(raw, list):
        if not raw:
            raise ValueError("seeds cannot be empty")
        seeds = []
        seen = set()
        for value in raw:
            seed = integer(value, 0)
            if seed in seen:
                raise ValueError(f"duplicate seed {seed}")
            seen.add(seed)
            seeds.append((seed, None))
        return seeds, False
    if isinstance(raw, dict):
        if not raw:
            raise ValueError("seed partitions cannot be empty")
        seeds = []
        seen = set()
        for part, items in raw.items():
            part = _nonempty(part, "partition")
            if not isinstance(items, list) or not items:
                raise ValueError(f"partition {part!r} needs a nonempty seed list")
            for value in items:
                seed = integer(value, 0)
                if seed in seen:
                    raise ValueError(f"seed {seed} cannot appear in multiple partitions")
                seen.add(seed)
                seeds.append((seed, part))
        return seeds, True
    raise ValueError("seeds must be a list of integers or a partition-to-seeds mapping")


def _parse_partitions(raw):
    if raw is None:
        return None
    if not isinstance(raw, dict) or not raw:
        raise ValueError("partitions must be a nonempty mapping of name to positive weight")
    weights = []
    for name in sorted(raw):
        key = _nonempty(name, "partition")
        weight = number(raw[name], 1e-12)
        weights.append((key, float(weight)))
    return weights


def _assign_partition(weights, mode, geometry, seed):
    total = sum(w for _, w in weights)
    slot = int(digest(["sim.matrix.partition.v1", mode, geometry, seed])[:16], 16) / (1 << 64)
    target = slot * total
    acc = 0.0
    for name, weight in weights:
        acc += weight
        if target < acc:
            return name
    return weights[-1][0]


def _normalize_army(value):
    if isinstance(value, dict) and "roster" in value:
        army = Army(**value)
    else:
        army = Army(value)
    return {
        "roster": [[kind, count] for kind, count in army.roster],
        "tactic": army.tactic,
        "techs": list(army.techs),
        "civ": army.civ,
        "age": army.age,
    }, army


def _parse_map_entry(entry, mode, shared_maps):
    allowed = _MATCH_MAP_KEYS if mode == "match" else _ARENA_MAP_KEYS
    terrains = MATCH_TERRAINS if mode == "match" else ARENA_TERRAINS
    if isinstance(entry, str):
        if entry in shared_maps:
            entry = shared_maps[entry]
        elif entry in terrains:
            entry = {"id": entry, "terrain": entry}
        else:
            raise ValueError(f"unknown {mode} map or terrain {entry!r}")
    _check_keys(entry, allowed, f"{mode} map")
    if "terrain" not in entry:
        raise ValueError("each map entry requires a terrain")
    terrain = entry["terrain"]
    if terrain not in terrains:
        raise ValueError(f"unsupported {mode} terrain {terrain!r}")
    map_id = _nonempty(entry.get("id", terrain), "map id")
    part = _nonempty(entry["partition"], "partition") if "partition" in entry else None
    overrides = {k: deepcopy(v) for k, v in entry.items() if k not in ("id", "partition")}
    return {"id": map_id, "terrain": terrain, "partition": part, "overrides": overrides}


def _shared_maps(raw):
    if raw is None:
        return {}, []
    if not isinstance(raw, list) or not raw:
        raise ValueError("top-level maps must be a nonempty list")
    by_id = {}
    ordered = []
    for item in raw:
        if isinstance(item, str):
            key = _nonempty(item, "map id")
            record = {"id": key, "terrain": key}
        elif isinstance(item, dict):
            if "terrain" not in item:
                raise ValueError("each map entry requires a terrain")
            key = _nonempty(item.get("id", item["terrain"]), "map id")
            record = dict(item, id=key)
        else:
            raise ValueError("each map entry must be a terrain string or object")
        if key in by_id:
            raise ValueError(f"duplicate map id {key!r}")
        by_id[key] = record
        ordered.append(record)
    return by_id, ordered


def _parse_mirrors(raw):
    values = [False, True] if raw is None else raw
    if not isinstance(values, list) or not values:
        raise ValueError("mirrors must be a nonempty list of booleans")
    out = []
    for item in values:
        if type(item) is not bool:
            raise ValueError(f"mirror flag must be boolean, got {item!r}")
        if item in out:
            raise ValueError("duplicate boolean in mirrors")
        out.append(item)
    return out


def _parse_rotations(raw, mode, n_seats):
    if mode == "arena":
        if raw is not None and raw != [0]:
            raise ValueError("arena supports horizontal mirroring only")
        return [0]
    if raw is None:
        return [0]
    if raw == "all":
        return list(range(n_seats))
    if not isinstance(raw, list) or not raw:
        raise ValueError("rotations must be 'all' or a nonempty list of integers")
    out = []
    seen_mod = set()
    for value in raw:
        rot = integer(value, 0)
        mod = rot % n_seats
        if mod in seen_mod:
            raise ValueError(f"duplicate physical rotation {rot} (mod {n_seats})")
        seen_mod.add(mod)
        out.append(rot)
    return out


def _side_key(seat_id, team, mode):
    if mode == "arena":
        return "left" if seat_id == 1 else "right"
    return f"team:{team}" if team is not None else f"seat:{seat_id}"


def _build_sides_and_seats(mode, config, labels=None, default_plan=""):
    seats = []
    sides = {}
    if mode == "match":
        teams = config["teams"]
        strategies = config.get("strategies", [])
        civs = config.get("civs", [])
        ages = config.get("ages", [])
        for idx, team in enumerate(teams, 1):
            side = _side_key(idx, team, mode)
            sides.setdefault(side, []).append(idx)
            seat = {
                "id": idx,
                "team": team,
                "side": side,
                "strategy": strategies[idx - 1] if strategies else default_plan,
                "civ": civs[idx - 1] if civs else "",
                "age": ages[idx - 1] if ages else 1,
            }
            if labels is not None:
                seat["label"] = labels[idx - 1]
            seats.append(seat)
    else:
        for idx, key in ((1, "left"), (2, "right")):
            army = config[key]
            side = _side_key(idx, None, mode)
            sides[side] = [idx]
            seats.append({
                "id": idx,
                "team": None,
                "side": side,
                "roster": deepcopy(army["roster"]),
                "tactic": army["tactic"],
                "techs": list(army["techs"]),
                "civ": army["civ"],
                "age": army["age"],
            })
    return sides, seats


def _match_config(base, overrides, rotation):
    raw = {**base, **overrides, "rotation": rotation}
    cfg = Match(**raw)
    out = {
        "teams": list(cfg.teams),
        "terrain": cfg.terrain,
        "spacing": cfg.spacing,
        "limit_s": cfg.limit_s,
        "hz": cfg.hz,
        "interval": cfg.interval,
        "cap": cfg.cap,
        "rotation": cfg.rotation,
    }
    if cfg.strategies:
        out["strategies"] = list(cfg.strategies)
    if cfg.stock is not None:
        out["stock"] = list(cfg.stock)
    if cfg.civs:
        out["civs"] = list(cfg.civs)
    if cfg.ages:
        out["ages"] = list(cfg.ages)
    return out


def _arena_config(left_dict, right_dict, base, overrides):
    raw = {**base, **overrides}
    _, left_army = _normalize_army(left_dict)
    _, right_army = _normalize_army(right_dict)
    cfg = Arena(left_army, right_army, **raw)
    return {
        "left": deepcopy(left_dict),
        "right": deepcopy(right_dict),
        "distance": cfg.distance,
        "terrain": cfg.terrain,
        "limit_s": cfg.limit_s,
        "hz": cfg.hz,
        "interval": cfg.interval,
        "gap": cfg.gap,
        "jitter": cfg.jitter,
    }


def _geometry_signature(mode, config):
    keys = _MATCH_GEOM_KEYS if mode == "match" else _ARENA_GEOM_KEYS
    if any(k not in config for k in keys):
        raise ValueError(f"missing {mode} geometry fields")
    return {"mode": mode, **{k: config[k] for k in keys}}


def build_plan(spec, *, book=None, systems=None):
    """Expand a sim.matrix.v1 spec into paired groups and sim.batch.v1 jobs."""
    _check_keys(spec, _TOP_KEYS, "matrix spec")
    if spec.get("schema") != "sim.matrix.v1":
        raise ValueError("expected schema 'sim.matrix.v1'")
    label = spec.get("label", "")
    if not isinstance(label, str):
        raise ValueError("label must be a string")
    if book is not None and not isinstance(book, dict):
        raise ValueError("book must be an in-memory openings dictionary")
    book_copy = deepcopy(book) if book is not None else None
    default_plan = book_copy.get("default", "") if isinstance(book_copy, dict) else ""
    if not isinstance(default_plan, str):
        default_plan = ""

    default_profiles = _unique_strings(spec.get("profiles", ["default"]), "profile")
    top_seeds = _parse_seeds(spec["seeds"]) if "seeds" in spec else None
    part_weights = _parse_partitions(spec.get("partitions"))
    shared_by_id, shared_list = _shared_maps(spec.get("maps"))

    cases = spec.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("matrix requires a nonempty list of cases")

    seen_cases = set()
    seen_groups = set()
    seen_jobs = set()
    map_seed_parts = {}
    geom_seed_parts = {}
    groups = []
    jobs = []
    partition_order = []
    partition_set = set()

    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("each case must be an object")
        mode = case.get("mode")
        if mode not in ("match", "arena"):
            raise ValueError(f"unsupported case mode {mode!r}")
        _check_keys(case, _MATCH_CASE_KEYS if mode == "match" else _ARENA_CASE_KEYS, f"{mode} case")
        case_id = _nonempty(case.get("id"), "case id")
        if case_id in seen_cases:
            raise ValueError(f"duplicate case id {case_id!r}")
        seen_cases.add(case_id)

        profiles = _unique_strings(case["profiles"], "profile") if "profiles" in case else default_profiles
        if "seeds" in case:
            seed_rows, seed_partitioned = _parse_seeds(case["seeds"])
        elif top_seeds is not None:
            seed_rows, seed_partitioned = top_seeds
        else:
            raise ValueError(f"case {case_id!r} needs seeds")

        raw_maps = case.get("maps", shared_list)
        if not isinstance(raw_maps, list) or not raw_maps:
            raise ValueError(f"case {case_id!r} needs a nonempty maps list")
        parsed_maps = []
        seen_map_ids = set()
        for entry in raw_maps:
            m = _parse_map_entry(entry, mode, shared_by_id)
            if m["id"] in seen_map_ids:
                raise ValueError(f"duplicate map id {m['id']!r} in case {case_id!r}")
            seen_map_ids.add(m["id"])
            parsed_maps.append(m)

        mirrors = _parse_mirrors(case.get("mirrors"))

        if mode == "match":
            if "teams" not in case:
                raise ValueError(f"match case {case_id!r} requires teams")
            teams = case["teams"]
            if not isinstance(teams, list) or len(teams) < 2:
                raise ValueError("teams must be a list of at least two seats")
            for t in teams:
                if t is not None:
                    integer(t, 0)
            labels = None
            if "seats" in case:
                labels = _unique_strings(case["seats"], "seat label")
                if len(labels) != len(teams):
                    raise ValueError("seats labels must match teams length")
            rotations = _parse_rotations(case.get("rotations"), mode, len(teams))
            base = {k: deepcopy(case[k]) for k in (
                "teams", "strategies", "civs", "ages",
                "spacing", "limit_s", "hz", "interval", "cap", "stock",
            ) if k in case}
        else:
            if "left" not in case or "right" not in case:
                raise ValueError(f"arena case {case_id!r} requires left and right armies")
            left_dict, _ = _normalize_army(case["left"])
            right_dict, _ = _normalize_army(case["right"])
            labels = None
            rotations = _parse_rotations(case.get("rotations"), mode, 2)
            base = {k: deepcopy(case[k]) for k in (
                "distance", "gap", "jitter", "limit_s", "hz", "interval",
            ) if k in case}

        orientations = [(rot, rev) for rot in rotations for rev in mirrors]
        if len(orientations) < 2:
            raise ValueError(f"case {case_id!r} needs at least two paired orientations")

        for m in parsed_maps:
            if m["partition"] is not None and seed_partitioned:
                raise ValueError("cannot mix map-level partitions with seed-level partitions")
            if (m["partition"] is not None or seed_partitioned) and part_weights is not None:
                raise ValueError("cannot mix ratio partitions with explicit map or seed partitions")

            # Validate base geometry once per map before expanding seeds/profiles.
            sample_cfg = (
                _match_config(base, m["overrides"], rotations[0])
                if mode == "match"
                else _arena_config(left_dict, right_dict, base, m["overrides"])
            )
            geometry = _geometry_signature(mode, sample_cfg)
            geom_key = digest(geometry)
            sides, seats = _build_sides_and_seats(mode, sample_cfg, labels=labels, default_plan=default_plan)

            for profile in profiles:
                for seed, seed_part in seed_rows:
                    if m["partition"] is not None:
                        partition = m["partition"]
                    elif seed_part is not None:
                        partition = seed_part
                    elif part_weights is not None:
                        partition = _assign_partition(part_weights, mode, geometry, seed)
                    else:
                        partition = "all"

                    # Enforce strict anti-leakage: same map+seed cannot span partitions.
                    ms_key = (mode, m["id"], seed)
                    if ms_key in map_seed_parts and map_seed_parts[ms_key] != partition:
                        raise ValueError(
                            f"partition leakage for {mode} map {m['id']!r} seed {seed}: "
                            f"{map_seed_parts[ms_key]!r} vs {partition!r}"
                        )
                    map_seed_parts[ms_key] = partition
                    gs_key = (geom_key, seed)
                    if gs_key in geom_seed_parts and geom_seed_parts[gs_key] != partition:
                        raise ValueError(
                            f"partition leakage for {mode} {m['terrain']!r} seed {seed}: "
                            f"{geom_seed_parts[gs_key]!r} vs {partition!r}"
                        )
                    geom_seed_parts[gs_key] = partition

                    if partition not in partition_set:
                        partition_set.add(partition)
                        partition_order.append(partition)

                    group_id = f"{case_id}::{m['id']}::{profile}::s{seed}"
                    if group_id in seen_groups:
                        raise ValueError(f"duplicate group id {group_id!r}")
                    seen_groups.add(group_id)

                    variants = []
                    for rot, rev in orientations:
                        if mode == "match":
                            orient = f"r{rot}-{'rev' if rev else 'fwd'}"
                            config = _match_config(base, m["overrides"], rot)
                        else:
                            orient = "rev" if rev else "fwd"
                            config = deepcopy(sample_cfg)
                        job_id = f"{group_id}::{orient}"
                        if job_id in seen_jobs:
                            raise ValueError(f"duplicate job id {job_id!r}")
                        seen_jobs.add(job_id)

                        job = {
                            "id": job_id,
                            "mode": mode,
                            "profile": profile,
                            "seed": seed,
                            "reverse": rev,
                            "config": config,
                        }
                        if mode == "match" and book_copy is not None:
                            job["book"] = deepcopy(book_copy)
                        if mode == "arena" and systems is not None:
                            job["config"] = dict(job["config"], systems=deepcopy(systems))
                        jobs.append(job)
                        variants.append({
                            "job_id": job_id,
                            "orientation": orient,
                            "rotation": rot,
                            "reverse": rev,
                            "input_digest": digest(job),
                        })

                    groups.append({
                        "group_id": group_id,
                        "case_id": case_id,
                        "mode": mode,
                        "map_id": m["id"],
                        "terrain": m["terrain"],
                        "profile": profile,
                        "partition": partition,
                        "seed": seed,
                        "sides": sides,
                        "seats": seats,
                        "variants": variants,
                    })

    return {
        "schema": "sim.matrix.plan.v1",
        "label": label,
        "spec_digest": digest(spec),
        "book_digest": digest(book_copy) if book_copy is not None else None,
        "partitions": partition_order,
        "groups": groups,
        "jobs": jobs,
    }


def batch_document(plan):
    """Export a sim.batch.v1 job document from a validated matrix plan."""
    validate_plan(plan)
    return {"schema": "sim.batch.v1", "jobs": deepcopy(plan["jobs"])}


def validate_plan(plan):
    """Verify structural integrity, seat identity invariance, and partition anti-leakage."""
    if not isinstance(plan, dict) or plan.get("schema") != "sim.matrix.plan.v1":
        raise ValueError("expected a sim.matrix.plan.v1 document")
    groups = plan.get("groups")
    jobs = plan.get("jobs")
    if not isinstance(groups, list) or not groups or not isinstance(jobs, list) or not jobs:
        raise ValueError("plan must contain nonempty groups and jobs")

    jobs_by_id = {}
    for job in jobs:
        if not isinstance(job, dict):
            raise ValueError("each planned job must be an object")
        jid = _nonempty(job.get("id"), "job id", allow_sep=True)
        if jid in jobs_by_id:
            raise ValueError(f"duplicate job id {jid!r} in plan")
        jobs_by_id[jid] = job

    referenced = set()
    seen_groups = set()
    map_seed_parts = {}
    geom_seed_parts = {}

    for group in groups:
        if not isinstance(group, dict):
            raise ValueError("each group must be an object")
        gid = _nonempty(group.get("group_id"), "group id", allow_sep=True)
        if gid in seen_groups:
            raise ValueError(f"duplicate group id {gid!r} in plan")
        seen_groups.add(gid)
        mode = group.get("mode")
        if mode not in ("match", "arena"):
            raise ValueError(f"unsupported group mode {mode!r}")
        part = _nonempty(group.get("partition"), "partition")
        map_id = _nonempty(group.get("map_id"), "map id")
        seed = integer(group.get("seed"), 0)
        sides = group.get("sides")
        seats = group.get("seats")
        if not isinstance(sides, dict) or not sides or not isinstance(seats, list) or len(seats) < 2:
            raise ValueError(f"group {gid!r} missing valid sides or seats")
        variants = group.get("variants")
        if not isinstance(variants, list) or len(variants) < 2:
            raise ValueError(f"group {gid!r} must contain at least two variants")

        seen_orient = set()
        baseline_identity = None
        baseline_geom = None
        for v in variants:
            if not isinstance(v, dict):
                raise ValueError(f"invalid variant in group {gid!r}")
            jid = _nonempty(v.get("job_id"), "job id", allow_sep=True)
            if jid not in jobs_by_id:
                raise ValueError(f"group {gid!r} references missing job {jid!r}")
            if jid in referenced:
                raise ValueError(f"job {jid!r} referenced by multiple groups")
            referenced.add(jid)
            job = jobs_by_id[jid]
            if (
                job.get("mode") != mode
                or job.get("profile") != group.get("profile")
                or type(job.get("seed")) is not int
                or job.get("seed") != seed
            ):
                raise ValueError(f"job {jid!r} metadata disagrees with group {gid!r}")
            if "input_digest" in v and v["input_digest"] != digest(job):
                raise ValueError(f"job {jid!r} input digest disagrees with variant")
            rev = v.get("reverse")
            rot = integer(v.get("rotation", 0), 0)
            if type(rev) is not bool or job.get("reverse") is not rev:
                raise ValueError(f"job {jid!r} reverse flag disagrees with variant")
            cfg = job.get("config")
            if not isinstance(cfg, dict):
                raise ValueError(f"job {jid!r} missing config")
            if mode == "match":
                teams = cfg.get("teams")
                if not isinstance(teams, list) or len(teams) < 2:
                    raise ValueError(f"job {jid!r} missing valid teams")
                n_seats = len(teams)
                cfg_rot = cfg.get("rotation", 0)
                if type(cfg_rot) is not int or cfg_rot != rot:
                    raise ValueError(f"job {jid!r} rotation disagrees with variant")
                orient_key = (rot % n_seats, rev)
                identity = {k: cfg.get(k) for k in ("teams", "strategies", "civs", "ages")}
            else:
                if rot != 0:
                    raise ValueError(f"arena job {jid!r} cannot use rotation")
                orient_key = (0, rev)
                identity = {"left": cfg.get("left"), "right": cfg.get("right")}
            if orient_key in seen_orient:
                raise ValueError(f"duplicate physical orientation {orient_key} in group {gid!r}")
            seen_orient.add(orient_key)
            cur_geom = digest(_geometry_signature(mode, cfg))
            if baseline_identity is None:
                baseline_identity = identity
                baseline_geom = cur_geom
            else:
                if identity != baseline_identity:
                    raise ValueError(f"seat identity changed across orientations in group {gid!r}")
                if cur_geom != baseline_geom:
                    raise ValueError(f"map geometry changed across orientations in group {gid!r}")

        ms_key = (mode, map_id, seed)
        if ms_key in map_seed_parts and map_seed_parts[ms_key] != part:
            raise ValueError(f"partition leakage for {mode} map {map_id!r} seed {seed}")
        map_seed_parts[ms_key] = part
        gs_key = (baseline_geom, seed)
        if gs_key in geom_seed_parts and geom_seed_parts[gs_key] != part:
            raise ValueError(f"partition leakage for {mode} map {map_id!r} seed {seed}")
        geom_seed_parts[gs_key] = part

    if referenced != jobs_by_id.keys():
        raise ValueError("plan jobs do not match referenced group variants")
    return jobs_by_id


def _classify_variant(job, variant, row, expected_seats, members_to_side, default_book_cache):
    job_id = variant["job_id"]
    base = {
        "job_id": job_id,
        "orientation": variant["orientation"],
        "rotation": variant["rotation"],
        "reverse": variant["reverse"],
    }
    if row == "DUPLICATE":
        return {**base, "status": "unexpected", "reason": "duplicate_row"}
    if row is None:
        return {**base, "status": "missing", "reason": "missing_row"}

    if "input" in row:
        allowed_inputs = {variant["input_digest"]}
        if job["mode"] == "match" and "book" not in job:
            if "default" not in default_book_cache:
                default_book_cache["default"] = openings()
            allowed_inputs.add(digest(dict(job, book=default_book_cache["default"])))
        if not isinstance(row["input"], str) or row["input"] not in allowed_inputs:
            return {**base, "status": "unexpected", "reason": "input_mismatch"}

    batch_status = row.get("status")
    if batch_status == "unsupported":
        return {**base, "status": "unsupported", "error": str(row.get("error", ""))}
    if batch_status == "error":
        return {**base, "status": "error", "error": str(row.get("error", ""))}
    if batch_status != "ok":
        return {**base, "status": "unexpected", "reason": f"unknown_batch_status:{batch_status!r}"}

    res = row.get("result")
    if not isinstance(res, dict):
        return {**base, "status": "unexpected", "reason": "missing_result"}
    res_seed = res.get("seed")
    if type(res_seed) is not int or res_seed != job["seed"]:
        return {**base, "status": "unexpected", "reason": "seed_mismatch"}

    players = res.get("players")
    if not isinstance(players, dict) or set(players.keys()) != set(expected_seats.keys()):
        return {**base, "status": "unexpected", "reason": "seat_mismatch"}
    for seat_key, seat_info in expected_seats.items():
        pdata = players[seat_key]
        if not isinstance(pdata, dict):
            return {**base, "status": "unexpected", "reason": "seat_mismatch"}
        pteam = pdata.get("team")
        if type(pteam) is bool or pteam != seat_info["team"]:
            return {**base, "status": "unexpected", "reason": "team_mismatch"}
        pciv = pdata.get("civ", "")
        if not isinstance(pciv, str) or pciv != seat_info["civ"]:
            return {**base, "status": "unexpected", "reason": "civ_mismatch"}

    game_status = res.get("status")
    winners = res.get("winners")
    if not isinstance(winners, list) or any(type(w) is not int for w in winners):
        return {**base, "status": "unexpected", "reason": "invalid_winners"}

    meta = {
        "tick": res.get("tick"),
        "time": res.get("time"),
        "fingerprint": res.get("fingerprint"),
    }
    if game_status == "win":
        key = tuple(sorted(winners))
        if len(set(winners)) != len(winners) or key not in members_to_side:
            return {**base, **meta, "status": "unexpected", "reason": "invalid_winners"}
        return {**base, **meta, "status": "win", "winner": members_to_side[key], "winners": list(key)}
    if game_status in ("draw", "timeout", "running"):
        if winners:
            return {**base, **meta, "status": "unexpected", "reason": f"{game_status}_with_winners"}
        return {**base, **meta, "status": game_status}
    return {**base, **meta, "status": "unexpected", "reason": f"unknown_game_status:{game_status!r}"}


def _aggregate(group_rows):
    outcome_counts = Counter(g["outcome"] for g in group_rows)
    wins = Counter(g["winner"] for g in group_rows if g["outcome"] == "win")
    job_counts = Counter()
    for g in group_rows:
        for v in g["variants"]:
            job_counts[v["status"]] += 1
    outcomes = {k: outcome_counts.get(k, 0) for k in GROUP_OUTCOMES}
    valid_groups = outcomes["win"] + outcomes["draw"] + outcomes["split"] + outcomes["incomplete"]
    effective_groups = outcomes["win"] + outcomes["draw"] + outcomes["split"]
    return {
        "planned_groups": len(group_rows),
        "planned_jobs": sum(g["planned_variants"] for g in group_rows),
        "valid_groups": valid_groups,
        "effective_groups": effective_groups,
        "decisive_groups": outcomes["win"],
        "outcomes": outcomes,
        "wins_by_side": dict(sorted(wins.items())),
        "direction_disagreements": sum(1 for g in group_rows if g["direction_disagreement"]),
        "job_outcomes": {k: job_counts.get(k, 0) for k in JOB_OUTCOMES},
    }


def summarize(plan, results):
    """Match sim.batch.results.v1 rows to a matrix plan and aggregate by group."""
    jobs_by_id = validate_plan(plan)
    if not isinstance(results, dict) or results.get("schema") != "sim.batch.results.v1":
        raise ValueError("expected a sim.batch.results.v1 document")
    raw_rows = results.get("rows")
    if not isinstance(raw_rows, list):
        raise ValueError("batch results must contain a rows list")

    rows_by_id = {}
    extra_rows = []
    malformed_rows = 0
    for row in raw_rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            malformed_rows += 1
            continue
        rid = row["id"]
        if rid not in jobs_by_id:
            extra_rows.append(rid)
            continue
        rows_by_id[rid] = "DUPLICATE" if rid in rows_by_id else row

    default_book_cache = {}
    group_rows = []
    for group in plan["groups"]:
        expected_seats = {str(s["id"]): s for s in group["seats"]}
        members_to_side = {tuple(sorted(members)): side for side, members in group["sides"].items()}
        variants = [
            _classify_variant(
                jobs_by_id[v["job_id"]],
                v,
                rows_by_id.get(v["job_id"]),
                expected_seats,
                members_to_side,
                default_book_cache,
            )
            for v in group["variants"]
        ]
        statuses = [v["status"] for v in variants]
        variant_counts = dict(sorted(Counter(statuses).items()))
        completed_variants = [v for v in variants if v["status"] in ("win", "draw", "timeout", "running")]
        raw_fps = {
            v["fingerprint"] if isinstance(v.get("fingerprint"), str) else None
            for v in completed_variants
        }
        fingerprints = sorted(fp for fp in raw_fps if fp is not None)
        fp_mismatch = len(raw_fps) > 1

        winner = None
        disagreement = False
        detail = None

        if any(s == "unexpected" for s in statuses) or fp_mismatch:
            outcome = "unexpected"
            if fp_mismatch:
                detail = "fingerprint_mismatch"
        elif any(s == "missing" for s in statuses):
            outcome = "missing"
        elif any(s in ("error", "unsupported") for s in statuses):
            outcome = "failed"
        elif any(s in ("timeout", "running") for s in statuses):
            outcome = "incomplete"
            keys = {(v["status"], v.get("winner")) for v in variants}
            disagreement = len(keys) > 1
            if disagreement:
                detail = "mixed_incomplete"
        else:
            keys = {(v["status"], v.get("winner")) for v in variants}
            if len(keys) == 1:
                only_status, only_winner = next(iter(keys))
                outcome = only_status
                winner = only_winner
            else:
                outcome = "split"
                disagreement = True
                detail = "opposite_winners" if all(s == "win" for s in statuses) else "win_draw"

        record = {
            "group_id": group["group_id"],
            "case_id": group["case_id"],
            "mode": group["mode"],
            "map_id": group["map_id"],
            "terrain": group["terrain"],
            "profile": group["profile"],
            "partition": group["partition"],
            "seed": group["seed"],
            "outcome": outcome,
            "winner": winner,
            "direction_disagreement": disagreement,
            "planned_variants": len(variants),
            "variant_counts": variant_counts,
            "fingerprints": fingerprints,
            "variants": variants,
        }
        if detail is not None:
            record["detail"] = detail
        group_rows.append(record)

    def group_by(key):
        buckets = {}
        for row in group_rows:
            buckets.setdefault(row[key], []).append(row)
        return {k: _aggregate(v) for k, v in buckets.items()}

    return {
        "schema": "sim.matrix.report.v1",
        "label": plan.get("label", ""),
        "spec_digest": plan["spec_digest"],
        "plan_digest": digest(plan),
        "book_digest": plan.get("book_digest"),
        "batch_summary": deepcopy(results.get("summary")),
        "extra_rows": extra_rows,
        "malformed_rows": malformed_rows,
        "summary": _aggregate(group_rows),
        "by_partition": group_by("partition"),
        "by_case": group_by("case_id"),
        "by_map": group_by("map_id"),
        "by_profile": group_by("profile"),
        "groups": group_rows,
    }


def _prepare_rules(value):
    """Preload valid Rules instances so extended profiles (e.g. civilizations) work via sim.batch."""
    if value is None or isinstance(value, Rules):
        return value
    try:
        if isinstance(value, (str, Path)):
            return Rules.load(value)
        if isinstance(value, dict):
            return Rules.from_dict(value)
    except (ValueError, TypeError, KeyError, OSError):
        # Pass invalid profiles through so sim.batch isolates them as 'unsupported'.
        return value
    return value


def run_matrix(spec, *, workers=1, rules=None, profiles=None, book=None, include_batch=False):
    """Plan (if needed), execute via sim.batch.run_batch, and return a group-level report."""
    integer(workers, 1)
    if not isinstance(spec, dict):
        raise ValueError("expected a sim.matrix.v1 spec or sim.matrix.plan.v1 plan")
    schema = spec.get("schema")
    if schema == "sim.matrix.v1":
        plan = build_plan(spec, book=book)
    elif schema == "sim.matrix.plan.v1":
        if book is not None:
            raise ValueError("pass book when building the plan")
        validate_plan(spec)
        plan = spec
    else:
        raise ValueError("expected schema 'sim.matrix.v1' or 'sim.matrix.plan.v1'")

    prepared_rules = _prepare_rules(rules)
    prepared_profiles = {k: _prepare_rules(v) for k, v in (profiles or {}).items()}
    batch_results = run_batch(
        plan["jobs"],
        workers=workers,
        rules=prepared_rules,
        profiles=prepared_profiles,
    )
    report = summarize(plan, batch_results)
    if include_batch:
        report["batch"] = batch_results
    return report


def _read_json(path):
    return json.loads(Path(path).read_text(encoding="utf8"))


def _write_new_json(path, data):
    path = Path(path)
    if path.exists():
        raise FileExistsError(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf8", newline="\n") as handle:
        json.dump(data, handle, ensure_ascii=False, allow_nan=False, indent=2)
        handle.write("\n")


def _parse_profile_flags(items):
    profiles = {}
    for item in items or ():
        name, sep, path = item.partition("=")
        if not sep or not name or not path:
            raise ValueError(f"expected NAME=PATH for --profile, got {item!r}")
        if name == "default" or name in profiles:
            raise ValueError(f"invalid or duplicate --profile name {name!r}")
        profiles[name] = Path(path)
    return profiles


def _report_has_issues(report):
    outcomes = report["summary"]["outcomes"]
    return (
        outcomes["failed"] > 0
        or outcomes["missing"] > 0
        or outcomes["unexpected"] > 0
        or bool(report["extra_rows"])
        or report["malformed_rows"] > 0
    )


def main(argv=None):
    cli = argparse.ArgumentParser(prog="python -m sim.matrix", description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", help="expand a sim.matrix.v1 spec into paired plan and batch jobs")
    p_plan.add_argument("file", type=Path, help="sim.matrix.v1 JSON file")
    p_plan.add_argument("--openings", type=Path, help="optional sim.openings.v1 JSON file")
    p_plan.add_argument("--output", type=Path, help="new file for sim.matrix.plan.v1 JSON")
    p_plan.add_argument("--batch-output", type=Path, help="new file for sim.batch.v1 jobs JSON")

    p_run = sub.add_parser("run", help="run a sim.matrix.v1 spec or plan via sim.batch and summarize")
    p_run.add_argument("file", type=Path, help="sim.matrix.v1 or sim.matrix.plan.v1 JSON file")
    p_run.add_argument("--workers", type=int, default=1)
    p_run.add_argument("--rules", type=Path, help="default sim.rules.v1 JSON file")
    p_run.add_argument("--profile", action="append", help="named profile as NAME=PATH (repeatable)")
    p_run.add_argument("--openings", type=Path, help="optional sim.openings.v1 JSON file")
    cli_output.options(p_run)

    p_sum = sub.add_parser("summarize", help="aggregate sim.batch.results.v1 against a saved plan")
    p_sum.add_argument("plan", type=Path, help="sim.matrix.plan.v1 JSON file")
    p_sum.add_argument("results", type=Path, help="sim.batch.results.v1 JSON file")
    p_sum.add_argument("--output", type=Path, help="new file for sim.matrix.report.v1 JSON")

    args = cli.parse_args(argv)
    try:
        from . import converted
        pair = converted.configured("match", args) if args.command in ("plan", "run") else None
        arena = converted.load("arena") if pair else None
        if args.command == "plan":
            book = _read_json(args.openings) if args.openings else None
            plan = build_plan(_read_json(args.file), book=book, systems=arena.options if arena else None)
            if args.batch_output:
                _write_new_json(args.batch_output, batch_document(plan))
            if args.output:
                _write_new_json(args.output, plan)
                preview = {
                    "schema": plan["schema"],
                    "label": plan["label"],
                    "spec_digest": plan["spec_digest"],
                    "partitions": plan["partitions"],
                    "planned_groups": len(plan["groups"]),
                    "planned_jobs": len(plan["jobs"]),
                }
                print(json.dumps(preview, ensure_ascii=False, indent=2, allow_nan=False))
            else:
                print(json.dumps(plan, ensure_ascii=False, indent=2, allow_nan=False))
            return

        if args.command == "run":
            book = _read_json(args.openings) if args.openings else None
            profiles = _parse_profile_flags(args.profile)
            spec = _read_json(args.file)
            if pair:
                profiles = converted.named_profiles(profiles)
                if spec.get("schema") == "sim.matrix.v1":
                    spec = build_plan(spec, book=book, systems=arena.options)
                else:
                    validate_plan(spec)
                    if converted.bind_jobs(spec["jobs"], pair, arena) != spec["jobs"]:
                        raise ValueError("该冻结计划没有绑定当前转换档的配套机制，请重新生成计划")
                book = None
            report = run_matrix(
                spec,
                workers=args.workers,
                rules=args.rules,
                profiles=profiles,
                book=book,
            )
        else:
            report = summarize(_read_json(args.plan), _read_json(args.results))

        if args.command == "run" and not args.output:
            path = cli_output.destination(args, "matrix")
            if path is not None:
                _write_new_json(path, report)
                cli_output.saved(args, path)
        if args.output:
            _write_new_json(args.output, report)
            preview = {k: v for k, v in report.items() if k != "groups"}
            print(json.dumps(preview, ensure_ascii=False, indent=2, allow_nan=False))
        else:
            print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))

        if _report_has_issues(report):
            raise SystemExit(1)
    except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
