"""Pinned local conversions. Never infer data provenance from a label or file name."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from .output import setting
from .rules import Rules, digest

KEY = "AOE2_PROFILE_DIR"
LIVE = "02d7d0dd0c1b8c9a21fe63f88185b1c8cf659e550277a1bf2e76cb50d5c27c82"
INDEX = "3f449ea2eab25f0898f4e864afb0fd08cb6658043a4670b9536f9c80bab3e692"
BOOK = "acc8b1d5bf26dac995cdbe29312482e86eadbf95865c295b182a99d545299209"
CIVS = "37727884d5c54799dfc85f7bb53a41ba5564a61e8b48c17ef3f2efc5cb2c10d5"
WEAPONS = "8e848f75c99d9583407997719b17aaf6ae367d99aa3a89d4866a6988414f51a0"
TITLES = {LIVE: "DAT 188329 · 联合转换档"}


@dataclass(frozen=True)
class Converted:
    rules: Rules
    options: dict
    rules_path: Path
    options_path: Path


def directory(root=None):
    folder = Path.cwd() if root is None else Path(root)
    local = setting(folder, KEY)
    if local is None:
        default = folder / 'data' / 'profiles'
        return default if default.is_dir() else None
    if not local.strip():
        raise ValueError(f"{KEY} 不能为空")
    return folder / local


def verified(mode, rules, options):
    if mode not in ("match", "arena"):
        raise ValueError("unknown conversion mode")
    if not isinstance(rules, Rules) or rules.fingerprint != LIVE:
        raise ValueError(f"{mode} 需要已核验的 {TITLES[LIVE]}，规则指纹不符")
    if not isinstance(options, dict) or digest(options) != (BOOK if mode == "match" else WEAPONS):
        raise ValueError(f"{mode} 的配套机制配置指纹不符")


def load(mode, folder=None):
    folder = directory() if folder is None else Path(folder)
    if folder is None:
        folder = Path.cwd() / "data" / "profiles"
    base = folder / "live-v1"
    a, b = base / "rules.json", base / ("openings.json" if mode == "match" else "systems.json")
    for path in (a, b):
        if not path.is_file():
            raise ValueError(f"缺少转换档 {path}。请设置 {KEY} 或指定 --profiles。不会使用简化档。")
    rules, options = Rules.load(a), json.loads(b.read_text(encoding="utf-8"))
    verified(mode, rules, options)
    return Converted(rules, options, a, b)


def wildlife_opening(pair):
    """The verified opening with separate animals. The base digest is checked before it is extended.

    A local ``wildlife.json`` beside the conversion supplies converted species. It has no pinned
    digest yet, so its origin is always reported. Without that file the bundled demonstration
    values are used and reported as such. Unknown species values raise instead of being filled in.
    """
    from . import wildlife
    verified("match", pair.rules, pair.options)
    path = pair.rules_path.with_name("wildlife.json")
    profile = wildlife.load(path if path.is_file() else None)
    if path.is_file():
        origin = profile.get("provenance")
        if (not isinstance(origin, dict) or origin.get("kind") != "converted"
                or origin.get("rules_sha256") != pair.rules.fingerprint):
            raise ValueError("本机野生动物参数没有绑定当前联合转换档的规则指纹")
    return wildlife.opening(pair.options, profile)


def load_index(pair):
    path = pair.rules_path.with_name("lookup.json")
    if not path.is_file():
        raise ValueError(f"缺少转换档的对象索引 {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if digest(raw) != INDEX or raw.get("rules_sha256") != pair.rules.fingerprint:
        raise ValueError("本机对象索引与联合转换档版本不符")
    return raw


def script_catalog(pair):
    from .per.host_catalog import Catalog
    index = load_index(pair)
    path = pair.rules_path.with_name("civilizations.json")
    if not path.is_file():
        return Catalog(pair.rules, index), ()
    data = json.loads(path.read_text(encoding="utf-8"))
    if digest(data) != CIVS:
        raise ValueError("本机文明脚本编号与联合转换档版本不符")
    labels = tuple(data["labels"])
    return Catalog(pair.rules, index, civilizations=data, labels=labels), labels


def apply_systems(config, pair):
    if not isinstance(config, dict):
        raise ValueError("expected a scenario or arena configuration")
    if "systems" in config:
        verified("arena", pair.rules, config["systems"])
    return dict(config, systems=pair.options)


def configured(mode, args):
    """Pin game-facing commands when a converted profile directory has been configured."""
    scenario = mode == "scenario"
    if scenario:
        mode = "arena"
    if mode not in ("match", "arena"):
        return None
    folder = directory()
    if folder is None:
        return None
    pair = load(mode, folder)
    if getattr(args, "rules", None) is not None and Rules.load(args.rules).fingerprint != pair.rules.fingerprint:
        raise ValueError(f"当前项目已指定 {TITLES[pair.rules.fingerprint]}，拒绝替换规则")
    option = ("book" if hasattr(args, "book") else "openings") if mode == "match" else "systems"
    custom = getattr(args, option, None)
    if custom is not None:
        verified(mode, pair.rules, json.loads(Path(custom).read_text(encoding="utf-8")))
    if mode == "match" and getattr(args, "systems", None):
        raise ValueError("联合转换档已绑定对局机制配置")
    if scenario and hasattr(args, "file"):
        args.file = apply_systems(json.loads(args.file.read_text(encoding="utf-8-sig")), pair)
    args.rules = pair.rules_path
    setattr(args, option, pair.options_path)
    return pair


def named_profiles(pairs):
    result = {}
    for name, value in pairs.items():
        rules = Rules.from_dict(value) if isinstance(value, dict) else Rules.load(value)
        if rules.fingerprint != LIVE:
            raise ValueError(f"配置 {name!r} 不是已核验的联合转换档")
        result[name] = rules
    return result


def bind_jobs(jobs, match, arena):
    """Pin inputs before their digests are taken, without modifying caller documents."""
    verified("match", match.rules, match.options)
    verified("arena", arena.rules, arena.options)
    bound = []
    for job in jobs:
        if not isinstance(job, dict):
            raise ValueError("invalid job")
        if job.get("mode") == "match":
            if "book" in job:
                verified("match", match.rules, job["book"])
            bound.append(dict(job, book=match.options))
        elif job.get("mode") in ("arena", "armies", "coastal", "scenario"):
            bound.append(dict(job, config=apply_systems(job["config"], arena)))
        else:
            raise ValueError("unknown job mode")
    return bound
