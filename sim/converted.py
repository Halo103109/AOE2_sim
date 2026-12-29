"""Pinned local conversions. Never infer data provenance from a label or file name."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from types import MappingProxyType

from .output import setting
from .rules import Rules, digest

KEY = "AOE2_PROFILE_DIR"
WILDLIFE_KEY = "AOE2_WILDLIFE_DIR"
LIVE = "02d7d0dd0c1b8c9a21fe63f88185b1c8cf659e550277a1bf2e76cb50d5c27c82"
INDEX = "3f449ea2eab25f0898f4e864afb0fd08cb6658043a4670b9536f9c80bab3e692"
BOOK = "acc8b1d5bf26dac995cdbe29312482e86eadbf95865c295b182a99d545299209"
CIVS = "37727884d5c54799dfc85f7bb53a41ba5564a61e8b48c17ef3f2efc5cb2c10d5"
WEAPONS = "8e848f75c99d9583407997719b17aaf6ae367d99aa3a89d4866a6988414f51a0"
TITLES = {LIVE: "DAT 188329 · 联合转换档"}
_HEX = frozenset("0123456789abcdef")


RMS_AUDIT_MODES = ("table_only", "source_verified", "report_only")


def _hex64(value):
    return type(value) is str and len(value) == 64 and all(c in _HEX for c in value)


DEFAULT_BUILD = 188329


@dataclass(frozen=True, slots=True)
class ProfilePin:
    """The audited content of one Build's joint conversion. The label is only for display."""
    build: int
    rules_sha256: str
    opening_sha256: str
    systems_sha256: str
    index_sha256: str
    civilizations_sha256: str
    relative_path: str      # one folder below the profiles directory
    label: str

    def __post_init__(self):
        if type(self.build) is not int or self.build <= 0:
            raise ValueError("ProfilePin.build must be a positive integer")
        for field in ("rules_sha256", "opening_sha256", "systems_sha256", "index_sha256", "civilizations_sha256"):
            if not _hex64(getattr(self, field)):
                raise ValueError(f"ProfilePin.{field} must be 64 lowercase hex chars")
        if type(self.relative_path) is not str or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", self.relative_path):
            raise ValueError("ProfilePin.relative_path must be one plain lowercase folder name")
        if (self.relative_path == "live-v1") != (self.build == DEFAULT_BUILD):
            raise ValueError(f"live-v1 belongs to Build {DEFAULT_BUILD} only")
        if type(self.label) is not str or not self.label.strip():
            raise ValueError("ProfilePin.label must be a non-empty string")


def _registry(*pins):
    """A read-only table by Build. Replays name their rules, so two Builds cannot share them."""
    for field in ("build", "relative_path", "rules_sha256"):
        if len({getattr(pin, field) for pin in pins}) != len(pins):
            raise ValueError(f"duplicate ProfilePin.{field}")
    return MappingProxyType({pin.build: pin for pin in pins})


# Audited conversions. Add a row after an independent audit, and never change an existing one.
# A new row does not move the default: ``load`` and everything built on it (Studio, commands,
# restore) keep to the LIVE group above, which is Build 188329, and refuse any other Build.
PROFILE_PINS = _registry(
    ProfilePin(188329, rules_sha256=LIVE, opening_sha256=BOOK, systems_sha256=WEAPONS, index_sha256=INDEX,
               civilizations_sha256=CIVS, relative_path="live-v1", label=TITLES[LIVE]),
)


@dataclass(frozen=True, slots=True)
class WildlifePin:
    """Pinned digests for one audited versioned wildlife release directory.

    Real hashes are added only after independent local DAT/RMS audit. Never add
    fabricated hashes or real game data to the public repository.
    """
    rules_sha256: str
    build: int
    release_sha256: str
    wildlife_sha256: str
    wildlife_file_sha256: str
    coverage_sha256: str
    coverage_file_sha256: str
    summary_file_sha256: str
    dat_sha256: str
    source_sha256: str
    config_sha256: str
    groups_sha256: str
    sources_sha256: str
    replaces_sha256: str
    opening_sha256: str | None = None
    derived_opening_sha256: str | None = None
    rms_reference_audit: str = "report_only"
    relative_path: str = ""
    label: str = ""

    def __post_init__(self):
        for field in (
            "rules_sha256",
            "release_sha256",
            "wildlife_sha256",
            "wildlife_file_sha256",
            "coverage_sha256",
            "coverage_file_sha256",
            "summary_file_sha256",
            "dat_sha256",
            "source_sha256",
            "config_sha256",
            "groups_sha256",
            "sources_sha256",
            "replaces_sha256",
        ):
            if not _hex64(getattr(self, field)):
                raise ValueError(f"WildlifePin.{field} must be 64 lowercase hex chars")
        if self.opening_sha256 is not None and not _hex64(self.opening_sha256):
            raise ValueError("WildlifePin.opening_sha256 must be null or 64 lowercase hex chars")
        if self.derived_opening_sha256 is not None:
            if not _hex64(self.derived_opening_sha256):
                raise ValueError("WildlifePin.derived_opening_sha256 must be null or 64 lowercase hex chars")
            if self.opening_sha256 is None:
                raise ValueError("WildlifePin.derived_opening_sha256 requires opening_sha256")
            if self.derived_opening_sha256 == self.opening_sha256:
                raise ValueError("WildlifePin.derived_opening_sha256 must differ from opening_sha256")
        if self.rms_reference_audit not in RMS_AUDIT_MODES:
            raise ValueError(f"WildlifePin.rms_reference_audit must be one of {RMS_AUDIT_MODES}")
        if self.rms_reference_audit == "report_only" and self.derived_opening_sha256 is not None:
            raise ValueError("WildlifePin with rms_reference_audit='report_only' cannot pin derived_opening_sha256")
        if type(self.build) is not int or self.build <= 0:
            raise ValueError("WildlifePin.build must be a positive integer")
        if type(self.relative_path) is not str:
            raise ValueError("WildlifePin.relative_path must be a string")
        if self.relative_path:
            rel = Path(self.relative_path)
            if rel.is_absolute() or ".." in rel.parts or rel.parts[:1] == ("live-v1",):
                raise ValueError("WildlifePin.relative_path must be a safe versioned path outside live-v1")
        if type(self.label) is not str:
            raise ValueError("WildlifePin.label must be a string")


# Keyed by Rules.fingerprint (64 lowercase hex). Intentionally empty until an authentic
# Build 188329 wildlife release is independently audited. Public stand-in tests patch
# this table in-process only.
WILDLIFE_DIGESTS: dict[str, WildlifePin] = {}


@dataclass(frozen=True)
class Converted:
    rules: Rules
    options: dict
    rules_path: Path
    options_path: Path
    wildlife_path: Path | None = None


@dataclass(frozen=True)
class VerifiedProfile:
    """All five documents of one registered Build, checked together by ``load_build``."""
    pin: ProfilePin
    folder: Path
    rules: Rules
    opening: dict
    systems: dict
    index: dict
    civilizations: dict

    def pair(self, mode):
        """The input of Studio and the commands. They still refuse any Build but the default."""
        if mode not in ("match", "arena"):
            raise ValueError("unknown conversion mode")
        name, options = ("openings.json", self.opening) if mode == "match" else ("systems.json", self.systems)
        return Converted(self.rules, options, self.folder / "rules.json", self.folder / name)


def directory(root=None):
    folder = Path.cwd() if root is None else Path(root)
    local = setting(folder, KEY)
    if local is None:
        default = folder / 'data' / 'profiles'
        return default if default.is_dir() else None
    if not local.strip():
        raise ValueError(f"{KEY} 不能为空")
    return folder / local


def wildlife_directory(root=None, explicit=None):
    """Resolve an explicit versioned wildlife release path from CLI or AOE2_WILDLIFE_DIR."""
    folder = Path.cwd() if root is None else Path(root)
    if explicit is not None:
        raw = str(explicit)
        if not raw.strip():
            raise ValueError("野生动物发布目录路径不能为空")
        return Path(explicit) if Path(explicit).is_absolute() else folder / explicit
    local = setting(folder, WILDLIFE_KEY)
    if local is None:
        return None
    if not local.strip():
        raise ValueError(f"{WILDLIFE_KEY} 不能为空")
    path = Path(local)
    return path if path.is_absolute() else folder / path


def wildlife_pin(rules_sha256: str) -> WildlifePin | None:
    """Return the validated pinned wildlife release record for ``rules_sha256``, if any."""
    if not _hex64(rules_sha256):
        return None
    pin = WILDLIFE_DIGESTS.get(rules_sha256)
    if pin is None:
        return None
    if not isinstance(pin, WildlifePin) or pin.rules_sha256 != rules_sha256:
        raise ValueError("WILDLIFE_DIGESTS 条目与规则指纹不匹配")
    return pin


def pin_for_release(
    folder,
    rules,
    *,
    opening_book=None,
    rms_sources=None,
    require_rms_source_check: bool = True,
    relative_path: str = "",
    label: str = "",
) -> WildlifePin:
    """Inspect a valid converter release folder and derive its exact WildlifePin.

    Read-only helper for public stand-in tests and post-audit pinning. Never mutates
    ``WILDLIFE_DIGESTS``. Releases containing ``source_kind="rms"`` maps require
    ``rms_sources`` by default (``require_rms_source_check=True``) so self-sealed JSON
    reports cannot mask new-pin admission; passing ``require_rms_source_check=False``
    produces an explicitly restricted ``rms_reference_audit="report_only"`` pin that
    cannot be promoted to full verified status. Table-only releases need no
    ``rms_sources`` (``rms_reference_audit="table_only"``). When ``opening_book`` is
    supplied for a qualified release, pins both ``opening_sha256`` and the deterministic
    ``derived_opening_sha256`` so runtime opening verification does not rely on
    self-sealed opening digests.
    """
    from . import wildlife
    rel = wildlife.load_release(
        folder,
        rules=rules,
        require_verified=False,
        rms_sources=rms_sources,
    )
    if require_rms_source_check and rel.rms_reference_audit == "report_only":
        raise ValueError(
            "该野生动物发布档包含 RMS 地图来源，仅凭自封报告无法独立核验外部引用依赖；"
            "请提供 rms_sources 核验原始 .rms 与引用文件，或显式设置 require_rms_source_check=False "
            "生成受限的 report_only 固定摘要 (RMS 源未独立核验)"
        )
    opening_sha = rel.opening_sha256
    derived_opening_sha = None
    if opening_book is not None:
        if not isinstance(opening_book, dict):
            raise ValueError("opening_book must be a JSON object")
        base_sha = digest(opening_book)
        if opening_sha is not None and opening_sha != base_sha:
            raise ValueError("opening_book 摘要与 wildlife.coverage.json 的 opening_sha256 不符 (摘要不符)")
        opening_sha = base_sha
        if rel.rms_reference_audit != "report_only":
            derived_opening_sha = wildlife._pinned_derived_opening_digest(opening_book, rel, rules=rules)
    return WildlifePin(
        rules_sha256=rel.rules_sha256,
        build=rel.build,
        release_sha256=rel.release_sha256,
        wildlife_sha256=rel.wildlife_sha256,
        wildlife_file_sha256=rel.wildlife_file_sha256,
        coverage_sha256=rel.coverage_sha256,
        coverage_file_sha256=rel.coverage_file_sha256,
        summary_file_sha256=rel.summary_file_sha256,
        dat_sha256=rel.dat_sha256,
        source_sha256=rel.source_sha256,
        config_sha256=rel.config_sha256,
        groups_sha256=rel.groups_sha256,
        sources_sha256=rel.sources_sha256,
        replaces_sha256=rel.replaces_sha256,
        opening_sha256=opening_sha,
        derived_opening_sha256=derived_opening_sha,
        rms_reference_audit=rel.rms_reference_audit,
        relative_path=relative_path,
        label=label or rel.profile["label"],
    )


def verified(mode, rules, options):
    if mode not in ("match", "arena"):
        raise ValueError("unknown conversion mode")
    if not isinstance(rules, Rules) or rules.fingerprint != LIVE:
        raise ValueError(f"{mode} 需要已核验的 {TITLES[LIVE]}，规则指纹不符")
    if not isinstance(options, dict) or digest(options) != (BOOK if mode == "match" else WEAPONS):
        raise ValueError(f"{mode} 的配套机制配置指纹不符")


def _profiles_root(folder):
    folder = directory() if folder is None else Path(folder)
    return Path.cwd() / "data" / "profiles" if folder is None else folder


def profile_pin(build) -> ProfilePin:
    """The registered row of a numeric Build. There is no fallback to another Build."""
    if type(build) is not int:
        raise ValueError("Build 必须是整数")
    pin = PROFILE_PINS.get(build)
    if pin is None:
        known = "、".join(map(str, sorted(PROFILE_PINS)))
        raise ValueError(f"Build {build} 没有已核验的转换档（已登记：{known}），不会改用其他版本")
    return pin


def verify_build(build, *, rules, opening, systems, index, civilizations) -> ProfilePin:
    """Accept five documents only if every one is the audited content of this Build."""
    pin = profile_pin(build)
    if not isinstance(rules, Rules) or rules.fingerprint != pin.rules_sha256:
        raise ValueError(f"规则与已核验的 Build {build} 不符")
    for name, data, expected in (("开局", opening, pin.opening_sha256), ("机制", systems, pin.systems_sha256),
                                 ("对象索引", index, pin.index_sha256),
                                 ("文明编号", civilizations, pin.civilizations_sha256)):
        if not isinstance(data, dict) or digest(data) != expected:
            raise ValueError(f"{name}与已核验的 Build {build} 不符")
    if index.get("rules_sha256") != pin.rules_sha256:
        raise ValueError(f"对象索引没有绑定 Build {build} 的规则")
    return pin


def load_build(build, folder=None) -> VerifiedProfile:
    """Read and verify the complete conversion of one explicitly chosen Build.

    ``folder`` is the profiles directory, as for ``load``. Both require all five files.
    """
    pin = profile_pin(build)
    base = _profiles_root(folder) / pin.relative_path
    data = {}
    for key, name in (("rules", "rules.json"), ("opening", "openings.json"), ("systems", "systems.json"),
                      ("index", "lookup.json"), ("civilizations", "civilizations.json")):
        path = base / name
        if not path.is_file():
            raise ValueError(f"缺少 Build {build} 的转换档 {path}，不会改用其他版本")
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            data[key] = Rules.from_dict(raw) if key == "rules" else raw
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            raise ValueError(f"Build {build} 的转换档 {path} 无法读取：{exc}") from exc
    verify_build(build, **data)
    return VerifiedProfile(pin, base, **data)


def load(mode, folder=None, *, wildlife_dir=None):
    base = _profiles_root(folder) / "live-v1"
    a, b = base / "rules.json", base / ("openings.json" if mode == "match" else "systems.json")
    for path in (a, b):
        if not path.is_file():
            raise ValueError(f"缺少转换档 {path}。请设置 {KEY} 或指定 --profiles。不会使用简化档。")
    rules, options = Rules.load(a), json.loads(b.read_text(encoding="utf-8"))
    verified(mode, rules, options)
    wpath = None
    if mode == "match" and wildlife_dir is not None:
        wpath = wildlife_directory(explicit=wildlife_dir)
    pair = Converted(rules, options, a, b, wildlife_path=wpath)
    # Keep the mode-specific diagnostics above, but admit only a complete joint
    # conversion. This also covers a built-in-only Studio and configured CLI jobs.
    other_mode = "arena" if mode == "match" else "match"
    other_path = base / ("systems.json" if mode == "match" else "openings.json")
    if not other_path.is_file():
        raise ValueError(f"缺少转换档 {other_path}，需要完整的 Build {DEFAULT_BUILD} 转换档")
    other = json.loads(other_path.read_text(encoding="utf-8"))
    verified(other_mode, rules, other)
    tables = load_script_tables(pair)
    opening, systems = (options, other) if mode == "match" else (other, options)
    verify_build(DEFAULT_BUILD, rules=rules, opening=opening, systems=systems,
                 index=tables.index, civilizations=tables.civilizations)
    return pair


def _live_v1_wildlife_path(pair) -> Path | None:
    if pair.rules_path and pair.rules_path.name == "rules.json":
        cand = pair.rules_path.with_name("wildlife.json")
        if cand.exists() or cand.is_symlink():
            return cand
    return None


def _pinned_release_path(pair, pin: WildlifePin) -> Path | None:
    if not pin.relative_path or not pair.rules_path or pair.rules_path.name != "rules.json":
        return None
    profiles_root = pair.rules_path.parent.parent
    return profiles_root / pin.relative_path


def resolve_wildlife(pair, *, source=None, mode=None, root=None):
    """Resolve wildlife for a verified conversion pair.

    Never overwrites or silently loads loose ``live-v1/wildlife.json``, and never
    silently activates unpinned candidate releases. Only a complete versioned release
    bound to ``pair.rules.fingerprint`` and matching ``WILDLIFE_DIGESTS`` is marked
    verified; ``calibrated`` and ``training_eligible`` remain false.
    """
    from . import wildlife

    verified("match", pair.rules, pair.options)
    if mode is not None and mode not in ("auto", "converted", "release_only", "illustrative"):
        raise ValueError(f"不支持的野生动物模式 {mode!r}")

    if mode == "illustrative":
        return wildlife.resolve(wildlife.DEMO_FLAG, rules=pair.rules, allow_demo=True)

    explicit = source
    if explicit is None:
        if pair.wildlife_path is not None:
            explicit = pair.wildlife_path
        else:
            explicit = wildlife_directory(root=root)

    if explicit is not None:
        if isinstance(explicit, str):
            if not explicit.strip():
                raise ValueError("野生动物配置路径不能为空")
            if explicit in wildlife.DEMO_NAMES:
                if mode in ("converted", "release_only"):
                    raise ValueError("已要求使用已核验的转换野生动物档，拒绝演示模式")
                return wildlife.resolve(wildlife.DEMO_FLAG, rules=pair.rules, allow_demo=True)
            if explicit == "converted":
                if mode == "release_only":
                    raise ValueError("野生动物来源 'converted' 与模式 'release_only' 冲突")
                explicit = None
                mode = "converted"
            elif explicit == "release_only":
                if mode == "converted":
                    raise ValueError("野生动物来源 'release_only' 与模式 'converted' 冲突")
                explicit = None
                mode = "release_only"
        elif explicit is wildlife.DEMO_FLAG:
            if mode in ("converted", "release_only"):
                raise ValueError("已要求使用已核验的转换野生动物档，拒绝演示模式")
            return wildlife.resolve(wildlife.DEMO_FLAG, rules=pair.rules, allow_demo=True)

    if explicit is not None:
        rel = wildlife.load_release(explicit, rules=pair.rules, require_verified=True)
        return wildlife.ResolvedWildlife(
            profile=rel.profile,
            source_kind="release",
            verified=rel.verified,
            release=rel,
        )

    pin = wildlife_pin(pair.rules.fingerprint)
    if pin is not None:
        cand = _pinned_release_path(pair, pin)
        if cand is not None and (cand.exists() or cand.is_symlink()):
            rel = wildlife.load_release(cand, rules=pair.rules, pin=pin, require_verified=True)
            return wildlife.ResolvedWildlife(
                profile=rel.profile,
                source_kind="release",
                verified=rel.verified,
                release=rel,
            )
        if mode in ("converted", "release_only"):
            detail = f"（期望位置：{pin.relative_path}）" if pin.relative_path else ""
            raise ValueError(f"缺少当前规则对应的已核验版本化野生动物发布档{detail}；请设置 {WILDLIFE_KEY} 或指定 --wildlife")

    if _live_v1_wildlife_path(pair) is not None:
        raise ValueError(
            "不再从 live-v1/wildlife.json 覆盖读取转换野生动物；"
            f"请使用独立版本化发布目录并核验固定摘要，或显式选择演示模式（illustrative）"
        )

    if mode in ("converted", "release_only"):
        raise ValueError("当前规则没有已核验的版本化野生动物发布档（候选版本不会静默启用）")

    return wildlife.resolve(wildlife.DEMO_FLAG, rules=pair.rules, allow_demo=True)


def wildlife_opening(pair, *, source=None, mode=None, root=None):
    """The verified opening with separate animals. The base digest is checked before it is extended.

    Versioned converted wildlife is selected strictly by rule fingerprint, explicit versioned
    source/directory, and pinned verifiable release digests (never by overwriting ``live-v1``).
    Unverified candidates are never silently enabled.

    Mode semantics:
    - ``"converted"`` requires full verification (both ``release_verified`` and ``opening_verified``).
      Partial certification (release-only pin or unpinned alternate base) is rejected.
    - ``"release_only"`` is an explicit research mode requiring ``release_verified=True`` and
      ``opening_verified=False``; it never masquerades as illustrative or fully verified, and is
      rejected when the opening is already fully verified.
    - ``"illustrative"`` explicitly returns bundled public demonstration values.
    - ``None`` / ``"auto"`` (backward-compatible legacy default) selects ``"converted"`` only when
      both release and opening are verified; otherwise it falls back to ``"illustrative"`` (unless
      a broken/forbidden configuration or an explicit unverified source path is supplied, which fails
      closed).
    """
    from . import wildlife

    verified("match", pair.rules, pair.options)
    if mode is not None and mode not in ("auto", "converted", "release_only", "illustrative"):
        raise ValueError(f"不支持的野生动物模式 {mode!r}")

    eff_source, eff_mode = source, mode
    if isinstance(eff_source, str):
        if not eff_source.strip():
            raise ValueError("野生动物配置路径不能为空")
        if eff_source == "converted":
            if eff_mode in ("illustrative", "release_only"):
                raise ValueError(f"野生动物来源 'converted' 与模式 {eff_mode!r} 冲突")
            eff_source, eff_mode = None, "converted"
        elif eff_source == "release_only":
            if eff_mode in ("illustrative", "converted"):
                raise ValueError(f"野生动物来源 'release_only' 与模式 {eff_mode!r} 冲突")
            eff_source, eff_mode = None, "release_only"
        elif eff_source in wildlife.DEMO_NAMES:
            if eff_mode in ("converted", "release_only"):
                raise ValueError("已要求使用已核验的转换野生动物档，拒绝演示模式")
            eff_source, eff_mode = None, "illustrative"
    elif eff_source is wildlife.DEMO_FLAG:
        if eff_mode in ("converted", "release_only"):
            raise ValueError("已要求使用已核验的转换野生动物档，拒绝演示模式")
        eff_source, eff_mode = None, "illustrative"

    if eff_mode == "illustrative":
        resolved = resolve_wildlife(pair, mode="illustrative", root=root)
        return wildlife.opening(pair.options, resolved, rules=pair.rules)

    if eff_mode == "converted":
        resolved = resolve_wildlife(pair, source=eff_source, mode="converted", root=root)
        return wildlife.opening(pair.options, resolved, rules=pair.rules, require_verified=True)

    if eff_mode == "release_only":
        resolved = resolve_wildlife(pair, source=eff_source, mode="release_only", root=root)
        book = wildlife.opening(pair.options, resolved, rules=pair.rules)
        ob = book["systems"]["wildlife"]["provenance"]["opening"]
        if ob["verified"] is True:
            raise ValueError(
                "当前野生动物发布档已与当前开局完整核验，请使用 'converted' 模式而非 'release_only' 模式"
            )
        return book

    resolved = resolve_wildlife(pair, source=eff_source, mode="auto", root=root)
    if resolved.source_kind == "illustrative":
        return wildlife.opening(pair.options, resolved, rules=pair.rules)
    book = wildlife.opening(pair.options, resolved, rules=pair.rules)
    ob = book["systems"]["wildlife"]["provenance"].get("opening")
    if isinstance(ob, dict) and ob.get("verified") is True:
        return book
    if eff_source is not None:
        raise ValueError(
            "显式指定的野生动物发布档尚未绑定当前开局摘要，当前开局未核验；"
            "如需研究运行请显式使用 mode='release_only' (开局未核验)"
        )
    demo = wildlife.resolve(wildlife.DEMO_FLAG, rules=pair.rules, allow_demo=True)
    return wildlife.opening(pair.options, demo, rules=pair.rules)


def load_index(pair):
    path = pair.rules_path.with_name("lookup.json")
    if not path.is_file():
        raise ValueError(f"缺少转换档的对象索引 {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if digest(raw) != INDEX or raw.get("rules_sha256") != pair.rules.fingerprint:
        raise ValueError("本机对象索引与联合转换档版本不符")
    return raw


@dataclass(frozen=True)
class ScriptTables:
    """Verified JSON inputs. Workers can bind these without reopening private paths."""
    index: dict
    civilizations: dict

    def bind(self, rules):
        from .per.host_catalog import Catalog
        if self.index.get("rules_sha256") != rules.fingerprint:
            raise ValueError("本机对象索引与规则版本不符")
        labels = tuple(self.civilizations["labels"])
        return Catalog(rules, self.index, civilizations=self.civilizations, labels=labels), labels


def load_script_tables(pair):
    index = load_index(pair)
    path = pair.rules_path.with_name("civilizations.json")
    if not path.is_file():
        raise ValueError(f"缺少转换档的文明脚本编号 {path}，不会使用内置编号")
    data = json.loads(path.read_text(encoding="utf-8"))
    if digest(data) != CIVS:
        raise ValueError("本机文明脚本编号与联合转换档版本不符")
    return ScriptTables(index, data)


def script_catalog(pair):
    return load_script_tables(pair).bind(pair.rules)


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
    from . import wildlife

    verified("match", match.rules, match.options)
    verified("arena", arena.rules, arena.options)
    bound = []
    for job in jobs:
        if not isinstance(job, dict):
            raise ValueError("invalid job")
        if job.get("mode") == "match":
            if "book" in job:
                verified("match", match.rules, job["book"])
            if "wildlife" in job:
                wspec = job["wildlife"]
                if wspec is None or (isinstance(wspec, str) and not wspec.strip()):
                    raise ValueError("批处理任务的 wildlife 配置不能为空")
                if wspec is wildlife.DEMO_FLAG or (isinstance(wspec, str) and wspec in wildlife.DEMO_NAMES):
                    book = wildlife_opening(match, mode="illustrative")
                elif wspec == "converted":
                    book = wildlife_opening(match, mode="converted")
                elif wspec == "release_only":
                    book = wildlife_opening(match, mode="release_only")
                elif isinstance(wspec, (str, Path)):
                    book = wildlife_opening(match, source=wspec, mode="converted")
                else:
                    raise ValueError("已配置联合转换档时，批处理 wildlife 必须指定已核验发布目录或显式演示模式")
                cleaned = {k: v for k, v in job.items() if k != "wildlife"}
                bound.append(dict(cleaned, book=book))
            else:
                bound.append(dict(job, book=match.options))
        elif job.get("mode") in ("arena", "armies", "coastal", "scenario"):
            if "wildlife" in job:
                raise ValueError("wildlife 仅适用于 match 模式")
            bound.append(dict(job, config=apply_systems(job["config"], arena)))
        else:
            raise ValueError("unknown job mode")
    return bound
