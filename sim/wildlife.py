"""Opt-in map animals of several species: herds, prey, defensive animals and predators.

Extends ``sim.livestock``. Animals with food stay ordinary harvest sites, so
``sim.harvest`` remains the only food ledger. Predators carry no food and are
no sites. Every number comes from the supplied profile. A value that is null
is unknown and refuses to load; nothing here fills in a number of its own.

The behavior is a bounded approximation, listed in ``sim/wildlife.md``. It is
not a claim about the original game's rules.
"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
import json
from math import cos, dist, floor, hypot, pi, sin
from pathlib import Path
import posixpath
from random import Random
import re

from .livestock import Livestock
from .map import CARDINAL
from .model import WILDLIFE_VIEWS
from .rules import Rules, digest, integer, number

SCHEMA = "sim.wildlife.v1"
OPENING_SCHEMA = "sim.wildlife.opening.v1"
OPENING_RULE = "replace_sites_copy_harvest_attach_groups_v1"
RELEASE_SCHEMA = "ab.release.wildlife.v1"
COVERAGE_SCHEMA = "ab.wildlife.coverage.v1"
SUMMARY_SCHEMA = "ab.wildlife.summary.v1"
COVERAGE_MEANING = "exported_wildlife_values_compared_with_source_not_engine_behaviour"
MANIFEST = "release.json"
RELEASE_FILES = frozenset({"wildlife.json", "wildlife.coverage.json", "wildlife.summary.json"})
ORIGINS = ("direct_source", "provable_derivation", "engine_approximation", "unknown")
NON_UNKNOWN_ORIGINS = ("direct_source", "provable_derivation", "engine_approximation")
_VALID_TERRAINS = frozenset({"open", "coast", "islands"})
_MAP_SOURCE_KINDS = frozenset({"rms", "table"})
_PROFILE_KEYS = frozenset({"schema", "label", "provenance", "species", "hunters", "sources", "replaces", "groups"})
_SITE_ARRAY_KEYS = ("sites", "site_sources", "site_groups", "site_reservations", "site_blocking")
BUNDLED = Path(__file__).with_name("wildlife.json")
PROVENANCE = ("illustrative", "converted")
DEMO_NAMES = ("demo", "illustrative")
DEMO_FLAG = object()
_HEX = frozenset("0123456789abcdef")
_FOOD = ("food", "speed")
_BODY = ("hp", "speed")
_FIGHT = ("attack", "reload", "reach", "leash")
# Behavior -> the values that must be known, and those that may be left out.
NEEDS = {
    "herd": ((*_FOOD, "capture_radius"), ()),
    "prey": ((*_FOOD, "hp", "flee_distance"), ("armor", "alarm_radius")),
    "defensive": ((*_FOOD, "hp", *_FIGHT), ("armor",)),
    "predator": ((*_BODY, *_FIGHT, "sight"), ("armor",)),
}
HUNTED = ("prey", "defensive")
MAY_BE_ZERO = ("armor", "alarm_radius")
_GROUP_KEYS = frozenset({
    "species",
    "weights",
    "count",
    "repeats",
    "distance",
    "spread",
    "terrains",
    "seats",
    "map_size",
    "scale",
    "min_group_separation",
    "avoid_forest_zone",
    "avoid_cliff_zone",
    "min_distance_to_map_edge",
})
_MAP_SIZE_KEYS = frozenset({"min_width", "max_width", "min_height", "max_height", "min_area", "max_area"})
_SCALE_KEYS = frozenset({"target", "by_seats", "by_area"})
_AREA_BAND_KEYS = frozenset({"min_area", "max_area", "value"})
_RELEASE_META_KEYS = frozenset({
    "schema",
    "build",
    "calibrated",
    "training_eligible",
    "rules_sha256",
    "source_sha256",
    "dat_sha256",
    "wildlife_sha256",
    "files",
})
_RELEASE_BINDING_KEYS = frozenset({
    "schema",
    "build",
    "release_sha256",
    "wildlife_sha256",
    "wildlife_file_sha256",
    "coverage_sha256",
    "coverage_file_sha256",
    "summary_file_sha256",
    "dat_sha256",
    "source_sha256",
    "groups_sha256",
    "sources_sha256",
    "replaces_sha256",
    "rms_reference_audit",
    "calibrated",
    "training_eligible",
})
_VERIFIED_RMS_AUDIT_MODES = frozenset({"table_only", "source_verified"})
_OPENING_BINDING_KEYS = frozenset({
    "schema",
    "rule",
    "verified",
    "base_opening_sha256",
    "wildlife_sha256",
    "groups_sha256",
    "sources_sha256",
    "replaces_sha256",
    "sources",
    "replaces",
    "derived_sources",
    "harvest_sha256",
    "sites_sha256",
    "derived_opening_sha256",
})
_RMS_MAP_KEYS = frozenset({
    "terrain",
    "source_kind",
    "source_name",
    "source_sha256",
    "file_digests",
    "resolved_includes",
    "resolved_defines",
    "groups",
    "neutral_wildlife",
    "non_wildlife_objects",
    "notices",
    "blockers",
})
_TABLE_MAP_KEYS = frozenset({
    "terrain",
    "source_kind",
    "source_name",
    "source_sha256",
    "evidence",
    "groups",
    "notices",
})
_RMS_GROUP_AUDIT_KEYS = frozenset({
    "group",
    "source_ref",
    "source_sha256",
    "unit_ids",
    "species_weights",
    "scaling",
    "field_origins",
    "unmodeled_conditions",
})
_TABLE_GROUP_AUDIT_KEYS = frozenset({
    "group",
    "source_ref",
    "source_sha256",
    "field_origins",
    "unmodeled_conditions",
})
_RMS_INCLUDE_KEYS = frozenset({"directive", "target", "resolved", "sha256", "drs_id"})
_RMS_INCLUDE_REQUIRED_KEYS = frozenset({"directive", "target", "resolved", "sha256"})
_RMS_INCLUDE_DIRECTIVES = frozenset({"#include", "#include_drs"})
_RMS_BAD_NOTICE_PREFIXES = (
    "unresolved_include",
    "unverified_include",
    "missing_include",
    "unmodeled_include",
    "external_dependency_unverified",
)
_RMS_INT_RE = re.compile(r"^-?(?:0|[1-9]\d*)$")
_RMS_TOKEN_RE = re.compile(r"<[A-Z_]+>|\{|\}|[^\s\{\}]+")
_VERIFIED_OPENING_CONTEXT: ContextVar[tuple[str, str, bool] | None] = ContextVar(
    "sim_wildlife_verified_opening", default=None
)
_SUPPLEMENT_BINDING_KEYS = frozenset({
    "status",
    "matched",
    "supplement_rules_sha256",
    "target_rules_sha256",
})
_COVERAGE_KEYS = frozenset({
    "schema",
    "build",
    "publishable",
    "version_matched",
    "calibrated",
    "training_eligible",
    "meaning",
    "source_sha256",
    "dat_sha256",
    "rules_sha256",
    "supplement_rules_sha256",
    "supplement_rules_binding",
    "bindings_sha256",
    "supplement_sha256",
    "opening_sha256",
    "wildlife_sha256",
    "required_terrains",
    "missing_terrains",
    "species",
    "hunters",
    "harvest_checks",
    "maps",
    "blockers",
    "notices",
    "sim_verification",
})
_RUNTIME_CONFIG_KEYS = ("schema", "label", "provenance", "species", "hunters")
ATTEMPTS = 400


class UnknownParameter(ValueError):
    """The profile names a value that its source has not supplied."""


@dataclass(frozen=True, slots=True)
class WildlifeRelease:
    """Verified or inspected converter release bundle matching ``ab.release.wildlife.v1``."""
    profile: dict
    build: int
    rules_sha256: str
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
    verified: bool
    opening_sha256: str | None = None
    rms_reference_audit: str = "table_only"     # "table_only", "report_only", or "source_verified"
    rms_sources_verified: bool = False
    calibrated: bool = False
    training_eligible: bool = False
    summary: dict | None = None


@dataclass(frozen=True, slots=True)
class ResolvedWildlife:
    """Result of selecting a wildlife configuration through the unified W1 resolver."""
    profile: dict
    source_kind: str        # "illustrative", "release", or "file"
    verified: bool
    calibrated: bool = False
    training_eligible: bool = False
    release: WildlifeRelease | None = None


@dataclass(frozen=True, slots=True)
class GroupSpec:
    names: tuple[str, ...]
    count: int
    near: float
    far: float
    spread: float
    terrains: tuple[str, ...] | None = None
    weights: tuple[tuple[str, Fraction], ...] | None = None
    repeats: int | None = None
    seats: tuple[int, int] | None = None
    map_size: dict | None = None
    scale: dict | None = None
    min_group_separation: float | None = None
    avoid_forest_zone: float | None = None
    avoid_cliff_zone: float | None = None
    min_distance_to_map_edge: float | None = None

    @property
    def legacy(self) -> bool:
        return (
            self.weights is None
            and self.repeats is None
            and self.seats is None
            and self.map_size is None
            and self.scale is None
            and self.min_group_separation is None
            and self.avoid_forest_zone is None
            and self.avoid_cliff_zone is None
            and self.min_distance_to_map_edge is None
        )


@dataclass(frozen=True, slots=True)
class Species:
    """``kind`` is the entry that supplies behavior, values and the harvest source."""
    name: str
    kind: str
    behavior: str
    food: int = 0
    hp: float = 0
    speed: float = 0
    armor: float = 0
    capture_radius: float = 0
    flee_distance: float = 0
    alarm_radius: float = 0
    attack: float = 0
    reload: float = 0
    reach: float = 0
    leash: float = 0
    sight: float = 0


@dataclass(frozen=True, slots=True)
class Hunter:
    range: float
    damage: float | None = None     # None: the attack of the unit's own rules
    reload: float | None = None


@dataclass(slots=True)
class Wild:
    """One animal. The position of an animal with food is that of its site."""
    species: str
    keeper: int = 0
    live: bool = True
    destination: tuple | None = None
    path: tuple = ()
    hp: float = 0
    home: tuple | None = None
    target: int = 0
    ready: int = 0
    rest: int = 0
    act: str = "idle"
    facing: int = 1


@dataclass(slots=True)
class Roamer(Wild):
    pos: tuple = (0., 0.)


def _keys(raw, allowed, label):
    if not isinstance(raw, dict):
        raise ValueError(f"{label} must be an object")
    if extra := set(raw) - set(allowed):
        raise ValueError(f"unknown {label} option: {sorted(map(str, extra))}")
    return raw


def _reject_constant(token):
    raise ValueError(f"invalid JSON constant in wildlife profile: {token}")


def _unique_pairs(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f"duplicate key {key!r} in wildlife profile")
        data[key] = value
    return data


def _hex64(value):
    return type(value) is str and len(value) == 64 and all(c in _HEX for c in value)


def _strict_loads(raw, label="wildlife profile"):
    if isinstance(raw, bytes):
        text = raw.decode("utf8")
    else:
        text = raw
    data = json.loads(
        text,
        parse_constant=_reject_constant,
        object_pairs_hook=_unique_pairs,
    )
    if not isinstance(data, dict):
        raise ValueError(f"{label} must be a JSON object")
    return data


def _strict_equal(a, b):
    """Type-strict JSON equality (distinguishing bool from int and float from int)."""
    if type(a) is not type(b):
        return False
    if type(a) is dict:
        return a.keys() == b.keys() and all(_strict_equal(a[k], b[k]) for k in a)
    if type(a) is list:
        return len(a) == len(b) and all(_strict_equal(x, y) for x, y in zip(a, b))
    return a == b


def _strict_num_equal(a, b, *, require_int=False, tol=0.0):
    if type(a) is bool or type(b) is bool:
        return False
    if require_int:
        return type(a) is int and type(b) is int and a == b
    if type(a) not in (int, float) or type(b) not in (int, float):
        return False
    return a == b if tol <= 0 else abs(a - b) <= tol


def _base_config_digest(doc):
    """Canonical digest of the runtime wildlife config excluding attached release/opening bindings."""
    prov = deepcopy(doc["provenance"])
    if isinstance(prov, dict):
        prov.pop("release", None)
        prov.pop("opening", None)
    base = {k: deepcopy(doc[k]) for k in _RUNTIME_CONFIG_KEYS if k in doc}
    base["provenance"] = prov
    return digest(base)


def _full_profile_digest(doc):
    """Canonical digest of a complete ``sim.wildlife.v1`` profile excluding ``provenance.release``."""
    cleaned = deepcopy(doc)
    prov = cleaned.get("provenance")
    if isinstance(prov, dict):
        if "opening" in prov:
            raise ValueError("完整野生动物发布配置不得预填 provenance.opening")
        prov.pop("release", None)
    return digest(cleaned)


@contextmanager
def _verified_opening_context(rules_sha256: str, config_sha256: str, opening_verified: bool):
    """Internal context token granted exclusively by ``sim.match.setup`` after ``verify_opening``."""
    token = _VERIFIED_OPENING_CONTEXT.set((rules_sha256, config_sha256, bool(opening_verified)))
    try:
        yield
    finally:
        _VERIFIED_OPENING_CONTEXT.reset(token)


def _opening_sites_digest(book):
    return digest({k: book[k] for k in _SITE_ARRAY_KEYS if k in book})


def _opening_digest_meta(ob):
    return {
        k: deepcopy(ob[k])
        for k in (
            "schema",
            "rule",
            "base_opening_sha256",
            "wildlife_sha256",
            "groups_sha256",
            "sources_sha256",
            "replaces_sha256",
            "sources",
            "replaces",
            "derived_sources",
            "harvest_sha256",
            "sites_sha256",
        )
    }


def _derived_opening_digest(book, opening_meta=None):
    """Canonical digest of a derived opening book and its deterministic opening metadata.

    Covers the entire derived opening (excluding ``provenance.opening``) together with all
    deterministic derivation metadata (excluding ``verified`` and ``derived_opening_sha256``),
    so any change to sites, harvest, groups, base digest, sources, replaces, or
    ``derived_sources`` changes the digest.
    """
    cleaned = deepcopy(book)
    ob = opening_meta
    raw_sys = cleaned.get("systems")
    if isinstance(raw_sys, dict) and isinstance(raw_sys.get("wildlife"), dict):
        prov = raw_sys["wildlife"].get("provenance")
        if isinstance(prov, dict):
            popped = prov.pop("opening", None)
            if ob is None:
                ob = popped
    if isinstance(ob, dict):
        return digest({"book": cleaned, "opening": _opening_digest_meta(ob)})
    return digest(cleaned)


def _build_release_binding(rel: WildlifeRelease) -> dict:
    return dict(
        schema=RELEASE_SCHEMA,
        build=rel.build,
        release_sha256=rel.release_sha256,
        wildlife_sha256=rel.wildlife_sha256,
        wildlife_file_sha256=rel.wildlife_file_sha256,
        coverage_sha256=rel.coverage_sha256,
        coverage_file_sha256=rel.coverage_file_sha256,
        summary_file_sha256=rel.summary_file_sha256,
        dat_sha256=rel.dat_sha256,
        source_sha256=rel.source_sha256,
        groups_sha256=rel.groups_sha256,
        sources_sha256=rel.sources_sha256,
        replaces_sha256=rel.replaces_sha256,
        rms_reference_audit=rel.rms_reference_audit,
        calibrated=False,
        training_eligible=False,
    )


def _check_release_binding_dict(raw, *, build_str=None):
    rel = _keys(raw, _RELEASE_BINDING_KEYS, "provenance.release")
    if set(rel) != _RELEASE_BINDING_KEYS:
        missing = sorted(_RELEASE_BINDING_KEYS - set(rel))
        raise ValueError(f"provenance.release missing required fields: {missing}")
    if rel.get("schema") != RELEASE_SCHEMA:
        raise ValueError(f"provenance.release.schema must be {RELEASE_SCHEMA}")
    build = rel.get("build")
    if type(build) is not int or build <= 0:
        raise ValueError("provenance.release.build must be a positive integer")
    if build_str is not None and str(build) != build_str:
        raise ValueError("provenance.release.build disagrees with provenance.build")
    if rel.get("rms_reference_audit") not in _VERIFIED_RMS_AUDIT_MODES:
        raise ValueError(
            "provenance.release.rms_reference_audit must be 'table_only' or 'source_verified' (RMS 引用审核受限)"
        )
    if rel.get("calibrated") is not False or rel.get("training_eligible") is not False:
        raise ValueError("converted wildlife release must state calibrated=false and training_eligible=false")
    for field in (
        "release_sha256",
        "wildlife_sha256",
        "wildlife_file_sha256",
        "coverage_sha256",
        "coverage_file_sha256",
        "summary_file_sha256",
        "dat_sha256",
        "source_sha256",
        "groups_sha256",
        "sources_sha256",
        "replaces_sha256",
    ):
        if not _hex64(rel.get(field)):
            raise ValueError(f"provenance.release.{field} must be 64 lowercase hex chars")
    return rel


def _check_opening_binding_dict(raw, *, release=None):
    ob = _keys(raw, _OPENING_BINDING_KEYS, "provenance.opening")
    if set(ob) != _OPENING_BINDING_KEYS:
        missing = sorted(_OPENING_BINDING_KEYS - set(ob))
        raise ValueError(f"provenance.opening missing required fields: {missing}")
    if ob.get("schema") != OPENING_SCHEMA:
        raise ValueError(f"provenance.opening.schema must be {OPENING_SCHEMA}")
    if ob.get("rule") != OPENING_RULE:
        raise ValueError(f"provenance.opening.rule must be {OPENING_RULE}")
    if type(ob.get("verified")) is not bool:
        raise ValueError("provenance.opening.verified must be a boolean")
    for field in (
        "base_opening_sha256",
        "wildlife_sha256",
        "groups_sha256",
        "sources_sha256",
        "replaces_sha256",
        "harvest_sha256",
        "sites_sha256",
        "derived_opening_sha256",
    ):
        if not _hex64(ob.get(field)):
            raise ValueError(f"provenance.opening.{field} must be 64 lowercase hex chars")
    if ob["base_opening_sha256"] == ob["derived_opening_sha256"]:
        raise ValueError("provenance.opening derived_opening_sha256 must differ from base_opening_sha256")
    sources = ob["sources"]
    if (
        not isinstance(sources, dict)
        or any(not isinstance(k, str) or not k or not isinstance(v, str) or not v for k, v in sources.items())
    ):
        raise ValueError("provenance.opening.sources must map species names to harvest source names")
    if digest(sources) != ob["sources_sha256"]:
        raise ValueError("provenance.opening.sources does not match sources_sha256 (摘要不符)")
    replaces = ob["replaces"]
    if not isinstance(replaces, list) or any(not isinstance(s, str) or not s for s in replaces):
        raise ValueError("provenance.opening.replaces must be a list of harvest source names")
    if digest(replaces) != ob["replaces_sha256"]:
        raise ValueError("provenance.opening.replaces does not match replaces_sha256 (摘要不符)")
    derived = ob["derived_sources"]
    if (
        not isinstance(derived, list)
        or any(not isinstance(s, str) or not s for s in derived)
        or derived != sorted(set(derived))
    ):
        raise ValueError("provenance.opening.derived_sources must be a sorted list of unique species names")
    if release is not None:
        for field in ("wildlife_sha256", "groups_sha256", "sources_sha256", "replaces_sha256"):
            if ob[field] != release[field]:
                raise ValueError(f"provenance.opening.{field} disagrees with provenance.release (摘要不符)")
    return ob


def _provenance(raw):
    origin = _keys(raw, ("kind", "note", "build", "rules_sha256", "release", "opening"), "provenance")
    kind = origin.get("kind")
    if kind not in PROVENANCE:
        raise ValueError(f"wildlife provenance must be one of {PROVENANCE}")
    for field in ("note", "build"):
        if field in origin and type(origin[field]) is not str:
            raise ValueError(f"wildlife provenance.{field} must be a string")
    if kind == "converted":
        sha = origin.get("rules_sha256")
        if not _hex64(sha):
            raise ValueError("converted wildlife requires a 64-character lowercase hex rules_sha256 (规则指纹无效)")
        if "opening" in origin and "release" not in origin:
            raise ValueError("provenance.opening requires provenance.release")
        if "release" in origin:
            if "build" not in origin:
                raise ValueError("verified release provenance requires provenance.build")
            rel = _check_release_binding_dict(origin["release"], build_str=origin["build"])
            if "opening" in origin:
                _check_opening_binding_dict(origin["opening"], release=rel)
    else:
        if "rules_sha256" in origin:
            raise ValueError("illustrative wildlife cannot declare rules_sha256")
        if "release" in origin:
            raise ValueError("illustrative wildlife cannot declare provenance.release")
        if "opening" in origin:
            raise ValueError("illustrative wildlife cannot declare provenance.opening")
    return origin


def _verify_release_binding(
    origin,
    rules,
    *,
    base_config_digest=None,
    full_profile_digest=None,
    groups_digest=None,
    sources_digest=None,
    replaces_digest=None,
    require_opening=False,
):
    from . import converted

    rel = _check_release_binding_dict(origin["release"], build_str=origin.get("build"))
    pin = converted.wildlife_pin(rules.fingerprint)
    if pin is None:
        raise ValueError(
            "未核验的野生动物发布档：当前规则没有已核验的固定摘要，不能标记为已核验 (未核验发布档)"
        )
    if pin.rms_reference_audit not in _VERIFIED_RMS_AUDIT_MODES:
        raise ValueError(
            "当前野生动物固定摘要的 RMS 引用仅经过自封报告核对 (report_only)，"
            "未独立核验原始 RMS 源文件，资格受限不能作为完整已核验发布档启用 (RMS 引用审核受限)"
        )
    checks = (
        ("rules_sha256", origin["rules_sha256"], pin.rules_sha256),
        ("build", rel["build"], pin.build),
        ("release_sha256", rel["release_sha256"], pin.release_sha256),
        ("wildlife_sha256", rel["wildlife_sha256"], pin.wildlife_sha256),
        ("wildlife_file_sha256", rel["wildlife_file_sha256"], pin.wildlife_file_sha256),
        ("coverage_sha256", rel["coverage_sha256"], pin.coverage_sha256),
        ("coverage_file_sha256", rel["coverage_file_sha256"], pin.coverage_file_sha256),
        ("summary_file_sha256", rel["summary_file_sha256"], pin.summary_file_sha256),
        ("dat_sha256", rel["dat_sha256"], pin.dat_sha256),
        ("source_sha256", rel["source_sha256"], pin.source_sha256),
        ("groups_sha256", rel["groups_sha256"], pin.groups_sha256),
        ("sources_sha256", rel["sources_sha256"], pin.sources_sha256),
        ("replaces_sha256", rel["replaces_sha256"], pin.replaces_sha256),
        ("rms_reference_audit", rel["rms_reference_audit"], pin.rms_reference_audit),
    )
    for field, actual, expected in checks:
        if actual != expected:
            raise ValueError(
                f"野生动物发布档 {field} 摘要与已核验固定摘要不符 (摘要不符)"
            )
    if base_config_digest is not None and base_config_digest != pin.config_sha256:
        raise ValueError("野生动物运行时参数摘要与已核验发布档不符 (摘要不符)")
    if full_profile_digest is not None and full_profile_digest != pin.wildlife_sha256:
        raise ValueError("完整野生动物发布配置摘要与已核验发布档不符 (摘要不符)")
    if groups_digest is not None and groups_digest != pin.groups_sha256:
        raise ValueError("野生动物生成组 groups 摘要与已核验发布档不符 (摘要不符)")
    if sources_digest is not None and sources_digest != pin.sources_sha256:
        raise ValueError("野生动物采集来源 sources 摘要与已核验发布档不符 (摘要不符)")
    if replaces_digest is not None and replaces_digest != pin.replaces_sha256:
        raise ValueError("野生动物替换规则 replaces 摘要与已核验发布档不符 (摘要不符)")
    if require_opening and "opening" not in origin:
        raise ValueError("已核验野生动物运行时配置缺少派生开局绑定 (provenance.opening)")
    if "opening" in origin:
        ob = _check_opening_binding_dict(origin["opening"], release=rel)
        for field, expected in (
            ("wildlife_sha256", pin.wildlife_sha256),
            ("groups_sha256", pin.groups_sha256),
            ("sources_sha256", pin.sources_sha256),
            ("replaces_sha256", pin.replaces_sha256),
        ):
            if ob[field] != expected:
                raise ValueError(f"派生开局绑定 {field} 与已核验固定摘要不符 (摘要不符)")
        if ob["verified"] is True:
            if pin.opening_sha256 is None or pin.derived_opening_sha256 is None:
                raise ValueError(
                    "当前野生动物固定摘要未绑定原始开局与派生开局摘要，不能声称派生开局已核验 (开局未核验)"
                )
            if ob["base_opening_sha256"] != pin.opening_sha256:
                raise ValueError("派生开局 base_opening_sha256 与已核验固定原始开局摘要不符 (摘要不符)")
            if ob["derived_opening_sha256"] != pin.derived_opening_sha256:
                raise ValueError("派生开局 derived_opening_sha256 与已核验固定派生开局摘要不符 (摘要不符)")
        elif (
            pin.opening_sha256 is not None
            and pin.derived_opening_sha256 is not None
            and ob["base_opening_sha256"] == pin.opening_sha256
        ):
            if ob["derived_opening_sha256"] != pin.derived_opening_sha256:
                raise ValueError("派生开局声明源自已核验固定原始开局，但派生结果与固定摘要不符 (摘要不符)")
            raise ValueError("派生开局与已核验固定开局一致，但 opening.verified 标记不一致")
    return True


def verify_rules(
    provenance,
    rules,
    *,
    base_config_digest=None,
    full_profile_digest=None,
    groups_digest=None,
    sources_digest=None,
    replaces_digest=None,
    require_opening=False,
):
    """Verify that converted wildlife provenance (and any release/opening pin) is bound to ``rules``."""
    origin = _provenance(provenance)
    if origin["kind"] != "converted":
        return origin
    if not isinstance(rules, Rules):
        raise TypeError("expected Rules to verify converted wildlife")
    if origin["rules_sha256"] != rules.fingerprint:
        raise ValueError(
            f"converted wildlife rules_sha256 {origin['rules_sha256']} does not match "
            f"selected rules fingerprint {rules.fingerprint} (规则指纹不符)"
        )
    if "release" in origin:
        _verify_release_binding(
            origin,
            rules,
            base_config_digest=base_config_digest,
            full_profile_digest=full_profile_digest,
            groups_digest=groups_digest,
            sources_digest=sources_digest,
            replaces_digest=replaces_digest,
            require_opening=require_opening,
        )
    return origin


def _check_harvest_derivation(raw_harvest, species, opening_binding, *, site_sources=None):
    if not isinstance(raw_harvest, dict):
        raise ValueError("已核验野生动物开局缺少 systems.harvest 对象")
    if digest(raw_harvest) != opening_binding["harvest_sha256"]:
        raise ValueError("派生开局 systems.harvest 与已核验绑定摘要不符 (摘要不符)")
    h_sources = raw_harvest.get("sources")
    if not isinstance(h_sources, dict):
        raise ValueError("已核验野生动物开局缺少 systems.harvest.sources")
    like = opening_binding["sources"]
    derived = set(opening_binding["derived_sources"])
    canonical_food = {
        sp.kind for sp in species.values() if sp.name == sp.kind and sp.behavior != "predator"
    }
    if not derived <= canonical_food:
        raise ValueError("派生开局 derived_sources 包含非法或非食物物种")
    if set(like) - set(species):
        raise ValueError("派生开局 sources 包含未知物种")
    present_sites = set(site_sources) if isinstance(site_sources, list) else None
    for sp in species.values():
        if sp.name != sp.kind or sp.behavior == "predator":
            continue
        if sp.kind not in h_sources:
            raise ValueError(f"派生开局缺少物种 {sp.kind!r} 的采集来源配置")
        if sp.kind in derived:
            base = like.get(sp.kind)
            if base not in h_sources:
                raise ValueError(f"派生开局缺少物种 {sp.kind!r} 的基础采集来源 {base!r}")
            expected = deepcopy(h_sources[base])
            if sp.behavior in HUNTED:
                expected["prep_seconds"] = 0
            if not _strict_equal(h_sources[sp.kind], expected):
                raise ValueError(
                    f"派生开局物种 {sp.kind!r} 的采集配置偏离确定性派生规则 (摘要不符)"
                )
        elif present_sites is not None and sp.kind not in present_sites:
            raise ValueError(
                f"派生开局物种 {sp.kind!r} 未声明于 derived_sources 且非既有开局站点来源 (派生规则不符)"
            )


def _verify_full_profile(doc, rules, *, expect_verified=None, release_obj=None):
    """Verify a complete ``sim.wildlife.v1`` document against its attached release binding."""
    _keys(doc, _PROFILE_KEYS, "wildlife profile")
    origin = _provenance(doc.get("provenance"))
    if "opening" in origin:
        raise ValueError("完整野生动物发布配置不得预填 provenance.opening")
    has_release = "release" in origin
    if expect_verified is True and not has_release:
        raise ValueError("野生动物核验状态与发布绑定不一致")
    if expect_verified is False and has_release:
        raise ValueError("野生动物核验状态与发布绑定不一致")
    if not has_release:
        if rules is not None:
            verify_rules(origin, rules)
        return origin, False

    rel = origin["release"]
    full_sha = _full_profile_digest(doc)
    base_cfg_sha = _base_config_digest(doc)
    groups_sha = digest(doc.get("groups", []))
    sources_sha = digest(doc.get("sources", {}))
    replaces_sha = digest(doc.get("replaces", []))

    for field, actual, expected in (
        ("wildlife_sha256", full_sha, rel["wildlife_sha256"]),
        ("groups_sha256", groups_sha, rel["groups_sha256"]),
        ("sources_sha256", sources_sha, rel["sources_sha256"]),
        ("replaces_sha256", replaces_sha, rel["replaces_sha256"]),
    ):
        if actual != expected:
            raise ValueError(f"野生动物完整配置 {field} 与 release 绑定不符 (摘要不符)")
    if release_obj is not None:
        for field, actual, expected in (
            ("release_sha256", rel["release_sha256"], release_obj.release_sha256),
            ("wildlife_sha256", full_sha, release_obj.wildlife_sha256),
            ("config_sha256", base_cfg_sha, release_obj.config_sha256),
            ("groups_sha256", groups_sha, release_obj.groups_sha256),
            ("sources_sha256", sources_sha, release_obj.sources_sha256),
            ("replaces_sha256", replaces_sha, release_obj.replaces_sha256),
        ):
            if actual != expected:
                raise ValueError(f"野生动物对象 {field} 与原始发布档不符 (摘要不符)")
    if not isinstance(rules, Rules):
        raise ValueError("核验包含 release 绑定的野生动物配置必须提供 Rules")
    verify_rules(
        origin,
        rules,
        base_config_digest=base_cfg_sha,
        full_profile_digest=full_sha,
        groups_digest=groups_sha,
        sources_digest=sources_sha,
        replaces_digest=replaces_sha,
    )
    return origin, True


def verify_opening(book, rules, *, base_opening=None, require_opening_verified=False):
    """Verify a wildlife-enabled opening book against release pins and optional independent base evidence.

    - Never trusts a self-sealed ``provenance.opening`` to claim ``verified=True``: when
      ``provenance.opening.verified`` is ``True``, both ``base_opening_sha256`` and
      ``derived_opening_sha256`` must match the independently pinned ``WildlifePin``
      in ``converted.WILDLIFE_DIGESTS[rules.fingerprint]``.
    - When ``base_opening`` is supplied, independently re-executes the deterministic
      conversion on ``(base_opening, reconstructed_release_profile)`` and requires exact
      equality with ``book`` (catching appended/removed sites, altered harvest multipliers,
      altered ``derived_sources``, zeroed ``base_opening_sha256``, and re-sealed digests).
    - When derived from a different unpinned base opening (or a pin without a pinned opening),
      ``provenance.opening.verified`` is ``False``, separating ``release_verified=True`` from
      ``opening_verified=False``. Pass ``require_opening_verified=True`` to reject unverified
      openings.
    """
    from . import converted

    if not isinstance(book, dict):
        raise ValueError("opening book must be an object")
    raw_sys = book.get("systems")
    if not isinstance(raw_sys, dict) or "wildlife" not in raw_sys:
        if base_opening is not None:
            raise ValueError("该开局未启用野生动物系统，无法与原始开局重算核验")
        if require_opening_verified:
            raise ValueError("该开局未启用已核验野生动物系统")
        return None
    wcfg = raw_sys["wildlife"]
    if not isinstance(wcfg, dict):
        raise ValueError("systems['wildlife'] must be a JSON object")
    species, _ = parse(wcfg)
    origin = _provenance(wcfg.get("provenance"))
    if "release" not in origin and "opening" not in origin:
        if rules is not None:
            verify_rules(origin, rules)
        if base_opening is not None:
            raise ValueError("该开局不包含发布档派生绑定信息，无法与原始开局重算核验")
        if require_opening_verified:
            raise ValueError("当前野生动物开局未经核验 (开局未核验)")
        return origin

    if not isinstance(rules, Rules):
        raise TypeError("expected Rules to verify a release-bound wildlife opening")
    verify_rules(
        origin,
        rules,
        base_config_digest=_base_config_digest(wcfg),
        require_opening=True,
    )
    pin = converted.wildlife_pin(rules.fingerprint)
    if "livestock" in raw_sys:
        raise ValueError("已核验野生动物开局不得同时保留 systems.livestock")
    ob = origin["opening"]
    _check_harvest_derivation(
        raw_sys.get("harvest"),
        species,
        ob,
        site_sources=book.get("site_sources"),
    )

    raw_wild = book.get("wildlife")
    if not isinstance(raw_wild, dict):
        raise ValueError("已核验野生动物开局缺少 wildlife 生成组配置")
    _groups(raw_wild, species)
    if digest(raw_wild["groups"]) != ob["groups_sha256"]:
        raise ValueError("派生开局 wildlife.groups 与已核验发布档不符 (摘要不符)")

    # Reconstruct the full sim.wildlife.v1 release profile from book + ob and bind it to pin.wildlife_sha256.
    clean_prov = deepcopy(wcfg["provenance"])
    clean_prov.pop("release", None)
    clean_prov.pop("opening", None)
    reconstructed = {
        "schema": wcfg["schema"],
        "label": wcfg["label"],
        "provenance": clean_prov,
        "species": deepcopy(wcfg["species"]),
        "hunters": deepcopy(wcfg["hunters"]),
        "sources": deepcopy(ob["sources"]),
        "replaces": deepcopy(ob["replaces"]),
        "groups": deepcopy(raw_wild["groups"]),
    }
    if digest(reconstructed) != pin.wildlife_sha256:
        raise ValueError("派生开局还原的完整野生动物配置与已核验发布档不符 (摘要不符)")

    if _opening_sites_digest(book) != ob["sites_sha256"]:
        raise ValueError("派生开局站点列表与已核验绑定摘要不符 (摘要不符)")
    if "site_sources" in book and book["site_sources"] is not None:
        named = book["site_sources"]
        if not isinstance(named, list) or len(named) != len(book.get("sites", [])):
            raise ValueError("site_sources must match sites")
        for key in _SITE_ARRAY_KEYS:
            if key in book and (not isinstance(book[key], list) or len(book[key]) != len(named)):
                raise ValueError(f"{key} must match sites")
        replaced = set(ob["replaces"])
        if any(src in replaced for src in named):
            raise ValueError("派生开局仍包含已被 replaces 移除的采集来源 (派生规则不符)")

    actual_derived_sha = _derived_opening_digest(book, ob)
    if actual_derived_sha != ob["derived_opening_sha256"]:
        raise ValueError("派生开局内容已被修改，与开局绑定摘要不符 (摘要不符)")
    if ob["verified"] is True and actual_derived_sha != pin.derived_opening_sha256:
        raise ValueError("派生开局内容与已核验固定派生开局摘要不符 (摘要不符)")

    if base_opening is not None:
        if not isinstance(base_opening, dict):
            raise ValueError("base_opening must be a JSON object")
        if digest(base_opening) != ob["base_opening_sha256"]:
            raise ValueError("派生开局 base_opening_sha256 与独立原始开局摘要不符 (摘要不符)")
        expected_book, expected_ob_core, expected_derived_sha = _derive_opening_core(
            base_opening,
            reconstructed,
            rules=rules,
            attach_release=origin["release"],
            check_pin=True,
        )
        expected_verified = bool(
            pin.opening_sha256 is not None
            and pin.derived_opening_sha256 is not None
            and expected_ob_core["base_opening_sha256"] == pin.opening_sha256
            and expected_derived_sha == pin.derived_opening_sha256
        )
        expected_book["systems"]["wildlife"]["provenance"]["opening"] = dict(
            **expected_ob_core,
            verified=expected_verified,
            derived_opening_sha256=expected_derived_sha,
        )
        if not _strict_equal(book, expected_book):
            raise ValueError("派生开局与独立原始开局的确定性重算结果不符，开局可能已被修改 (重算不符)")

    if require_opening_verified and ob["verified"] is not True:
        raise ValueError("当前派生开局未核验：仅发布档已核验，当前开局未绑定已核验固定原始开局 (开局未核验)")
    return origin


def parse(config):
    """Return ``(species, hunters)``. Reports every unknown value at once."""
    _keys(config, ("schema", "label", "provenance", "species", "hunters"), "wildlife")
    if config.get("schema") != SCHEMA:
        raise ValueError(f"expected {SCHEMA}")
    if not isinstance(config.get("label"), str) or not config["label"]:
        raise ValueError("wildlife requires a label")
    _provenance(config.get("provenance"))
    raw = config.get("species")
    if not isinstance(raw, dict) or not raw:
        raise ValueError("wildlife requires at least one species")
    species, unknown = {}, []
    for name, row in raw.items():
        if not isinstance(name, str) or not name or not isinstance(row, dict):
            raise ValueError("malformed species")
        kind = name
        if "as" in row:
            kind = _keys(row, ("as",), f"species {name}")["as"]
            row = raw.get(kind)
            if not isinstance(row, dict) or "as" in row:
                raise ValueError(f"species {name} must stand in for a complete species")
        behavior = row.get("behavior")
        if behavior not in NEEDS:
            raise ValueError(f"species {kind} needs a behavior from {tuple(NEEDS)}")
        required, optional = NEEDS[behavior]
        _keys(row, ("behavior", *required, *optional), f"species {kind}")
        missing = [key for key in (*required, *row) if row.get(key) is None]
        if missing:
            if kind == name:
                unknown += [f"{kind}.{key}" for key in dict.fromkeys(missing)]
            continue
        values = {}
        for key in (*required, *optional):
            if key not in row:
                continue
            values[key] = integer(row[key], 1) if key == "food" else number(row[key])
            if values[key] <= 0 and key not in MAY_BE_ZERO:
                raise ValueError(f"species {kind}.{key} must be positive")
        species[name] = Species(name, kind, behavior, **values)
    hunters = {}
    for name, row in _keys(config.get("hunters", {}), config.get("hunters", {}), "hunters").items():
        _keys(row, ("range", "damage", "reload"), f"hunter {name}")
        if row.get("range") is None or any(v is None for v in row.values()):
            unknown += [f"hunters.{name}.{key}" for key in ("range", "damage", "reload")
                        if key == "range" and row.get(key) is None or key in row and row[key] is None]
            continue
        values = {key: number(v) for key, v in row.items()}
        if any(v <= 0 for v in values.values()):
            raise ValueError(f"hunter {name} needs positive values")
        hunters[name] = Hunter(**values)
    if unknown:
        raise UnknownParameter("野生动物参数未知，需要由转换资料提供：" + "、".join(dict.fromkeys(unknown)))
    return species, hunters


class Wildlife(Livestock):
    def __init__(self, config):
        self.species, self.hunters = parse(config)
        self.provenance = deepcopy(config["provenance"])
        self.label = config["label"]
        self.config = digest(config)     # part of the world checksum: other numbers, other world
        self._base_config = _base_config_digest(config)
        self.release_verified = False
        self.opening_verified = False
        self.verified = False
        self.animals = {}       # site id -> Wild, including carcasses
        self.predators = {}     # own number -> Roamer, living ones only
        self.clocks = {}        # hunting unit -> tick of its next strike
        self.unplaced = []
        self.tally = Counter()
        self._next = 1

    # ----- hooks shared with sim.livestock --------------------------------------------
    def verify_rules(self, rules, *, opening_verified=None):
        has_release = isinstance(self.provenance, dict) and "release" in self.provenance
        origin = verify_rules(
            self.provenance,
            rules,
            base_config_digest=self._base_config,
            require_opening=has_release,
        )
        rel_ok = origin["kind"] == "converted" and "release" in origin and "opening" in origin
        claimed_open = bool(rel_ok and origin["opening"]["verified"] is True)
        if opening_verified is None:
            open_ok = bool(claimed_open and self.opening_verified)
        else:
            open_ok = bool(claimed_open and opening_verified)
        self.release_verified = rel_ok
        self.opening_verified = open_ok
        self.verified = bool(rel_ok and open_ok)
        return origin

    def bind(self, w):
        has_release = isinstance(self.provenance, dict) and "release" in self.provenance
        ctx = _VERIFIED_OPENING_CONTEXT.get()
        if has_release:
            if ctx is None or ctx[0] != w.rules.fingerprint or ctx[1] != self.config:
                raise ValueError(
                    "包含发布档绑定的野生动物系统必须经 match.setup 完整核验开局后创建，不能直接构造 World 绕过开局校验"
                )
            self.verify_rules(w.rules, opening_verified=ctx[2])
            expected_open = bool(self.provenance["opening"]["verified"])
            if self.opening_verified is not expected_open:
                raise ValueError("野生动物开局核验状态与开局上下文不一致")
        else:
            self.verify_rules(w.rules, opening_verified=False)
        if w.harvest is None:
            raise ValueError("wildlife requires harvest")
        if self.release_verified:
            if w.systems is None or not isinstance(w.systems.settings, dict):
                raise ValueError("已核验野生动物缺少系统绑定配置")
            if digest(w.systems.settings.get("wildlife")) != self.config:
                raise ValueError("已核验野生动物运行时配置摘要不一致 (摘要不符)")
            _check_harvest_derivation(
                w.systems.settings.get("harvest"),
                self.species,
                self.provenance["opening"],
            )
        if missing := sorted(set(self.hunters) - set(w.rules.types)):
            raise ValueError(f"wildlife hunters are not in the rules: {missing}")
        for field, source in w.harvest.farm_sources.items():
            if self.tracks(source):
                raise ValueError(f"farm {field!r} cannot use wildlife source {source!r}")
        for sp in self.species.values():
            if sp.behavior == "predator":
                continue
            w.harvest.check(sp.kind, "food", "land")
            source = w.harvest.sources[sp.kind]
            if source.decay_start == "on_register":
                raise ValueError(f"a living {sp.kind} cannot decay from the start")
            if source.growth is not None:
                raise ValueError(f"wildlife source {sp.kind!r} cannot use regrowing supply")
            if sp.behavior not in HUNTED:
                continue
            workers = source.gatherers or tuple(
                k for k, t in w.rules.types.items() if "food" in t.gathers and t.medium == "land")
            if not workers:
                raise ValueError(f"{sp.kind} has no eligible land food gatherers")
            if missing := sorted(set(workers) - set(self.hunters)):
                raise ValueError(f"{sp.kind} must be killed first, but these workers cannot hunt: {missing}")
            longest = max(self.hunters[k].range for k in workers)
            if sp.behavior == "defensive" and sp.leash <= longest:
                raise ValueError(f"{sp.kind}.leash must exceed the hunting range {longest}")

    def tracks(self, source):
        return isinstance(source, str) and source in self.species

    def check(self, kind, medium, farm, blocks, *, source=None, amount=None):
        super().check(kind, medium, farm, blocks, source=source, amount=amount)
        if source is None:
            return
        sp = self.species[source]
        if sp.behavior == "predator":
            raise ValueError(f"predator {source!r} carries no food and cannot be a resource site")
        if sp.name != sp.kind:
            raise ValueError(
                f"wildlife alias {source!r} cannot be registered as a harvest source; "
                f"use {sp.kind!r} or Wildlife.add()"
            )
        if amount is not None and amount != sp.food:
            raise ValueError(f"wildlife {source!r} site requires {sp.food} food, got {amount}")

    def register(self, uid, source, pos=None):
        if pos is None:
            raise ValueError(f"wildlife site {uid} requires a home position")
        if uid in self.animals:
            raise ValueError(f"wildlife site {uid} is already registered")
        sp = self.species[source]
        if sp.behavior == "predator":
            raise ValueError(f"predator {source!r} cannot be registered as a resource site")
        if sp.name != sp.kind:
            raise ValueError(f"wildlife alias {source!r} cannot be registered as a harvest source")
        self.animals[uid] = Wild(source, hp=sp.hp, home=tuple(pos))
        self.tally[f"{source}/placed"] += 1

    def reach(self, uid):
        sp = self.species[self.animals[uid].species]
        return sp.capture_radius if sp.behavior == "herd" else None

    def pace(self, uid):
        return self.species[self.animals[uid].species].speed

    def holds(self, uid):
        a = self.animals.get(uid)
        return a is not None and a.live and self.species[a.species].behavior in HUNTED

    def work(self, w, unit, uid):
        """A hunter stays at a living animal. Harvest yields nothing before the kill."""
        if self.holds(uid):
            return True
        ready = super().work(w, unit, uid)
        a = self.animals.get(uid)
        if a is not None and not a.live:
            a.act = "carcass"
        return ready

    def ready_in(self, w, unit):
        return max(0, self.clocks.get(unit.id, 0) - w.tick) if self.holds(unit.order.target) else 0

    def view(self, cls):
        return WILDLIFE_VIEWS[cls]

    # ----- population -----------------------------------------------------------------
    def add(self, w, name, pos):
        """Place one animal and return its site id, or 0 for a predator."""
        if name not in self.species:
            raise ValueError(f"unknown wildlife species {name!r}")
        sp, pos = self.species[name], tuple(pos)
        if sp.behavior == "predator":
            if not w.grid.contains(pos) or not w.grid.allows(pos, "land"):
                raise ValueError("animal on invalid terrain")
            self.predators[self._next] = Roamer(name, hp=sp.hp, home=pos, pos=pos)
            self._next += 1
            self.tally[f"{name}/placed"] += 1
            w._dirty = True
            return 0
        uid = w.resource("food", pos, sp.food, source=sp.kind)
        if name != sp.kind:
            self.animals[uid].species = name
            self.tally[f"{sp.kind}/placed"] -= 1
            if not self.tally[f"{sp.kind}/placed"]:
                del self.tally[f"{sp.kind}/placed"]
            self.tally[f"{name}/placed"] += 1
        return uid

    # ----- observation ----------------------------------------------------------------
    def _seen(self, w, owner, pos):
        """The same rule as World._visibility. Predators are no sites, so the World skips them."""
        eyes = w.systems.vision(w, owner)
        return any(u.owner in eyes and not u.inside
                   and hypot(u.x-pos[0], u.y-pos[1]) <= (2. if u.builders_needed else w.spec(u).sight)
                   for u in w.units.values())

    def row(self, handle, a, pos):
        sp = self.species[a.species]
        act = "walk" if a.act == "idle" and a.destination is not None else a.act
        return handle, a.species, sp.behavior, act, pos, a.hp, sp.hp, a.keeper

    def fields(self, w, owner):
        rows = [self.row(-i, self.animals[uid], entry[2])
                for i, (uid, entry) in enumerate(w.players[owner].resources.items(), 1)
                if uid in self.animals and entry[-1] == w.tick and entry[3] > 0]
        rows += sorted(self.row(0, a, a.pos) for a in self.predators.values()
                       if self._seen(w, owner, a.pos))
        return {"livestock": self.public(w, owner), "wildlife": tuple(rows)}

    def referee(self, w):
        """Every animal of the map, in the row format of a seat. Never for a seat."""
        return [(uid, self.row(uid, a, w.nodes[uid].pos)) for uid, a in self.animals.items()
                if w.nodes[uid].amount] + [(0, self.row(0, a, a.pos)) for a in self.predators.values()]

    # ----- one tick -------------------------------------------------------------------
    def finish(self, w):
        self.capture(w)
        for uid, a in self.animals.items():
            if a.live and not w.nodes[uid].amount:
                self._die(a)
        self.clocks = {uid: tick for uid, tick in self.clocks.items() if uid in w.units}
        self._hunt(w)
        self._defend(w)
        bites = []
        for uid, a in self.animals.items():
            if a.live:
                self._act(w, w.nodes[uid], a, bites)
        for a in self.predators.values():
            self._act(w, a, a, bites)
        self._bite(w, bites)
        self.capture(w)

    @staticmethod
    def _die(a):
        a.live, a.keeper, a.target, a.destination, a.path = False, 0, 0, None, ()
        a.hp, a.act = 0, "carcass"

    @staticmethod
    def _nearest(w, rows):
        """Closest unit. An exact tie is drawn, so that no seat number decides it."""
        best = min(d for d, _ in rows)
        tied = [u for d, u in rows if d - best < 1e-9]
        if len(tied) == 1:
            return tied[0]
        return w.rng("wildlife").choice(sorted(tied, key=lambda u: (u.owner, u.id)))

    @staticmethod
    def _exposed(w, u):
        """A unit on open land that an animal can meet."""
        spec = w.spec(u)
        return not (u.inside or u.builders_needed or spec.footprint or spec.medium != "land"
                    or w.players[u.owner].defeated)

    def _hunt(self, w):
        """Workers with a gather order strike in range. All strikes of a tick land together."""
        hits = defaultdict(list)
        for u in w.units.values():
            if (u.order.verb != "gather" or u.returning or not self.holds(u.order.target)
                    or not self._exposed(w, u)):
                continue
            hunter, node = self.hunters.get(u.kind), w.nodes[u.order.target]
            gap = dist(u.pos, node.pos)
            if (hunter is None or gap > min(hunter.range, w.spec(u).sight) + 1e-8
                    or u.cargo and u.cargo_kind != node.kind or self.clocks.get(u.id, 0) > w.tick):
                continue
            hits[node.id].append((gap, u))
        for uid, rows in hits.items():
            a, node = self.animals[uid], w.nodes[uid]
            sp = self.species[a.species]
            for _, u in rows:
                spec, hunter = w.spec(u), self.hunters[u.kind]
                power = spec.attack if hunter.damage is None else hunter.damage
                actual = min(a.hp, max(1, power - sp.armor))
                a.hp -= actual
                self.clocks[u.id] = w.tick + max(1, w.ticks(hunter.reload or spec.reload))
                self.tally[f"{a.species}/strikes"] += 1
                w.event("hunt_strike", u.id, owner=u.owner, target=uid, species=a.species,
                        pos=node.pos, damage=actual, hp=a.hp)
            if a.hp <= 0:
                self._die(a)
                self.tally[f"{a.species}/killed"] += 1
                w.event("wildlife_killed", uid, species=a.species, pos=node.pos,
                        owners=sorted({u.owner for _, u in rows}))
                continue
            foe = self._nearest(w, rows)
            if sp.behavior == "prey":
                self._flee(w, node, a, sp, foe)
            elif a.target not in w.units:
                self._chase(w, a, foe)

    def _defend(self, w):
        """Armed units near a predator use their own weapon clock against it. No order exists for it."""
        if not self.predators:
            return
        hits = defaultdict(list)
        for u in w.units.values():
            spec = w.spec(u)
            if not spec.attack or u.aiming or u.ready > w.tick or not self._exposed(w, u):
                continue
            near = [(gap, key) for key, a in self.predators.items()
                    if spec.minimum <= (gap := dist(u.pos, a.pos)) <= spec.radius + max(
                        spec.reach, self.species[a.species].reach) + 1e-8]
            if near:
                hits[min(near)[1]].append((min(near)[0], u))
        for key, rows in hits.items():
            a = self.predators[key]
            sp = self.species[a.species]
            for _, u in rows:
                spec = w.spec(u)
                actual = min(a.hp, max(1, spec.attack - sp.armor))
                a.hp -= actual
                u.ready = w.tick + max(1, w.ticks(spec.reload))
                self.tally[f"{a.species}/strikes"] += 1
                w.event("wildlife_struck", u.id, owner=u.owner, species=a.species, pos=a.pos,
                        damage=actual, hp=a.hp)
            if a.hp <= 0:
                del self.predators[key]
                self.tally[f"{a.species}/killed"] += 1
                w.event("wildlife_killed", 0, species=a.species, pos=a.pos,
                        owners=sorted({u.owner for _, u in rows}))
            elif a.target not in w.units:
                self._chase(w, a, self._nearest(w, rows))

    @staticmethod
    def _chase(w, a, foe):
        a.target, a.destination, a.path = foe.id, None, ()
        a.facing = w.players[foe.owner].slot.facing or 1

    def _flee(self, w, node, a, sp, threat):
        """Run straight away from the threat, or as close to that as open land allows."""
        side = w.players[threat.owner].slot.facing or 1
        dx, dy = node.pos[0]-threat.x, node.pos[1]-threat.y
        size = hypot(dx, dy)
        dx, dy = (dx/size, dy/size) if size > 1e-9 else (float(side), 0.)
        for part in (1, .5):
            for step in range(5):
                for sign in ((1, -1) if step else (1,)):
                    # Turning toward the seat's own forward direction first keeps mirrored maps equal.
                    turn = sign * side * step * pi / 8
                    end = (node.pos[0] + part*sp.flee_distance*(dx*cos(turn) - dy*sin(turn)),
                           node.pos[1] + part*sp.flee_distance*(dx*sin(turn) + dy*cos(turn)))
                    if (w.grid.contains(end) and w.grid.allows(end, "land")
                            and w.grid.straight(node.pos, end, "land")):
                        a.destination, a.path, a.act = end, (end,), "flee"
                        return

    def _act(self, w, body, a, bites):
        sp = self.species[a.species]
        if sp.behavior == "herd":
            if a.destination is not None:
                self._move(w, body, a)
        elif sp.behavior == "prey":
            if a.destination is None and sp.alarm_radius:
                near = [(gap, u) for u in w.units.values()
                        if (gap := dist(u.pos, body.pos)) <= sp.alarm_radius and self._exposed(w, u)]
                if near:
                    self._flee(w, body, a, sp, self._nearest(w, near))
            self._stride(w, body, a, sp)
        else:
            self._fight(w, body, a, sp, bites)

    def _fight(self, w, body, a, sp, bites):
        if body is a and not w.grid.allows(a.pos, "land"):
            # A foundation can be laid over an animal that is no site. Step aside.
            if free := w.grid.around(a.pos, 6, "land", facing=a.facing):
                a.pos, a.path = free[0], ()
        foe = w.units.get(a.target)
        if a.target and (foe is None or not self._exposed(w, foe)
                         or dist(foe.pos, a.home) > sp.leash + sp.reach):
            foe = None
            self._give_up(w, a)
        if foe is None and sp.behavior == "predator" and w.tick >= a.rest:
            near = [(gap, u) for u in w.units.values()
                    if (gap := dist(u.pos, body.pos)) <= sp.sight and self._exposed(w, u)
                    and dist(u.pos, a.home) <= sp.leash]
            if near:
                foe = self._nearest(w, near)
                self._chase(w, a, foe)
        if foe is not None:
            if dist(body.pos, foe.pos) - w.spec(foe).radius <= sp.reach + 1e-8:
                a.destination, a.path, a.act = None, (), "attack"
                if a.ready <= w.tick:
                    a.ready = w.tick + max(1, w.ticks(sp.reload))
                    bites.append((a, sp, foe.id))
                return
            a.act = "chase"
            if not a.path or dist(a.destination, foe.pos) > .5:
                a.destination = foe.pos
                if not self._plan(w, body, a):
                    self._give_up(w, a)
        if a.destination is not None and not a.path and not self._plan(w, body, a):
            a.destination = None
        self._stride(w, body, a, sp)

    def _give_up(self, w, a):
        """Forget the unit and walk home. Look for no other one for a moment."""
        a.target, a.path, a.act = 0, (), "return"
        a.destination, a.rest = a.home, w.tick + 2*w.hz

    @staticmethod
    def _plan(w, body, a):
        """Animals follow the real obstacles. They belong to no seat, so no map memory applies."""
        end = a.destination
        if not w.grid.allows(end, "land"):
            return False
        a.path = ((end,) if w.grid.straight(body.pos, end, "land")
                  else tuple(w.grid.route(body.pos, end, "land", 0, a.facing)))
        return bool(a.path)

    def _stride(self, w, body, a, sp):
        if a.path:
            self._walk(w, body, a, w.grid, sp.speed)
        if a.destination is None and a.act != "attack" or a.act == "attack" and not a.target:
            a.act = "idle"

    def _bite(self, w, bites):
        fallen = []
        for a, sp, uid in bites:
            victim = w.units[uid]
            power = max(1, sp.attack - w.spec(victim).armor)
            actual = min(victim.hp, power)
            victim.hp -= actual
            self.tally[f"{a.species}/bites"] += 1
            w.event("damage", 0, target=uid, damage=actual, weapon=a.species,
                    overkill=power-actual, hp=victim.hp)
            if actual and victim.hp <= 0:
                fallen.append((a, victim))
        for a, victim in fallen:
            self.tally[f"{a.species}/units_killed"] += 1
            w.kill(victim, 0, reason="wildlife")

    # ----- records --------------------------------------------------------------------
    def state(self):
        def common(a):
            return [a.species, a.keeper, a.live, a.destination, a.path, a.hp, a.home, a.target,
                    a.ready, a.rest, a.act, a.facing]
        return {"config": self.config, "animals": [[uid, *common(a)] for uid, a in sorted(self.animals.items())],
                "predators": [[key, a.pos, *common(a)] for key, a in sorted(self.predators.items())],
                "clocks": sorted(self.clocks.items()), "tally": sorted(self.tally.items()),
                "unplaced": list(self.unplaced), "next": self._next}

    def card(self):
        """What a page must say about these animals: where the numbers come from."""
        rel = self.provenance.get("release") if isinstance(self.provenance, dict) else None
        extra = {"rms_reference_audit": rel["rms_reference_audit"]} if isinstance(rel, dict) and "rms_reference_audit" in rel else {}
        return dict(label=self.label, provenance=deepcopy(self.provenance), config=self.config,
                    verified=bool(self.verified), release_verified=bool(self.release_verified),
                    opening_verified=bool(self.opening_verified),
                    calibrated=False, training_eligible=False,
                    unplaced=list(self.unplaced), species={name: sp.behavior for name, sp in self.species.items()},
                    **extra)

    def report(self, w):
        """Counts per species for the referee, with the origin of the numbers."""
        rows = {}
        for name, sp in self.species.items():
            own = [(uid, a) for uid, a in self.animals.items() if a.species == name]
            counts = {key.rpartition("/")[2]: n for key, n in sorted(self.tally.items())
                      if key.rpartition("/")[0] == name}
            if not counts:
                continue
            alive = sum(a.live for _, a in own) + sum(a.species == name for a in self.predators.values())
            entries = [w.harvest._nodes[uid] for uid, _ in own]
            rows[name] = dict(behavior=sp.behavior, alive=alive, **counts)
            if own:
                rows[name].update(owned=sum(bool(a.keeper) for _, a in own),
                                  food_left=sum(w.nodes[uid].amount for uid, _ in own),
                                  food_collected=sum(e.collected for e in entries),
                                  food_decayed=sum(e.decayed for e in entries))
        rel = self.provenance.get("release") if isinstance(self.provenance, dict) else None
        extra = {"rms_reference_audit": rel["rms_reference_audit"]} if isinstance(rel, dict) and "rms_reference_audit" in rel else {}
        return dict(label=self.label, provenance=deepcopy(self.provenance), config=self.config,
                    verified=bool(self.verified), release_verified=bool(self.release_verified),
                    opening_verified=bool(self.opening_verified),
                    calibrated=False, training_eligible=False,
                    species=rows, unplaced=list(self.unplaced), **extra)

    def audit(self, w):
        prior_rel = self.release_verified
        prior_open = self.opening_verified
        prior_ver = self.verified
        has_release = isinstance(self.provenance, dict) and "release" in self.provenance
        try:
            origin = verify_rules(
                self.provenance,
                w.rules,
                base_config_digest=self._base_config,
                require_opening=has_release,
            )
            expected_rel = origin["kind"] == "converted" and "release" in origin and "opening" in origin
            expected_open = bool(expected_rel and origin["opening"]["verified"] is True)
            expected_ver = bool(expected_rel and expected_open)
            if prior_rel is not expected_rel or prior_open is not expected_open or prior_ver is not expected_ver:
                raise ValueError("inconsistent wildlife verification status")
            if expected_rel:
                if w.systems is None or not isinstance(w.systems.settings, dict):
                    raise ValueError("missing systems settings for verified wildlife")
                if digest(w.systems.settings.get("wildlife")) != self.config:
                    raise ValueError("inconsistent wildlife runtime config digest")
                _check_harvest_derivation(
                    w.systems.settings.get("harvest"),
                    self.species,
                    origin["opening"],
                )
        except (ValueError, TypeError) as exc:
            raise AssertionError(str(exc)) from exc
        seen = Counter()
        for uid, a in self.animals.items():
            sp, node = self.species.get(a.species), w.nodes.get(uid)
            if sp is None or sp.behavior == "predator":
                raise AssertionError(f"invalid wildlife species for site {uid}")
            hunted = sp.behavior in HUNTED
            entry = w.harvest._nodes.get(uid)
            if (node is None or entry is None or w.harvest.source(uid) != sp.kind
                    or entry.initial_amount != sp.food
                    or not isinstance(a.home, tuple) or len(a.home) != 2 or not w.grid.contains(a.home)
                    or a.keeper and (hunted or a.keeper not in w.players or not a.live)
                    or sp.behavior == "herd" and a.destination is not None and not a.keeper
                    or a.live and (not node.amount or not w.grid.allows(node.pos, "land"))
                    or not a.live and (a.destination is not None or a.target)
                    or hunted and a.live != (a.hp > 0)
                    or hunted and a.live and node.amount != sp.food):
                raise AssertionError(f"invalid wildlife state for site {uid}")
            seen[a.species] += 1
        for uid in w.nodes:
            src = w.harvest.source(uid)
            if self.tracks(src) and uid not in self.animals:
                raise AssertionError(f"unregistered wildlife site {uid}")
        pred = Counter()
        for a in self.predators.values():
            sp = self.species.get(a.species)
            if (sp is None or sp.behavior != "predator" or a.hp <= 0 or a.keeper
                    or not isinstance(a.home, tuple) or len(a.home) != 2 or not w.grid.contains(a.home)):
                raise AssertionError("invalid predator state")
            pred[a.species] += 1
        for name, sp in self.species.items():
            placed = self.tally.get(f"{name}/placed", 0)
            if sp.behavior == "predator":
                if pred[name] + self.tally.get(f"{name}/killed", 0) != placed:
                    raise AssertionError(f"inconsistent predator placement tally for {name}")
            elif seen[name] != placed:
                raise AssertionError(f"inconsistent wildlife placement tally for {name}")


# ----- versioned converter release manifest / coverage reader -------------------------
def _check_unqualified(doc, label):
    for flag in ("calibrated", "training_eligible"):
        if doc.get(flag) is not False:
            raise ValueError(f"{label} must state {flag}=false (不允许声明已标定或可训练)")


def _release_folder(source) -> Path:
    if isinstance(source, str) and not source.strip():
        raise ValueError("野生动物发布目录路径不能为空")
    path = Path(source)
    if path.is_symlink():
        raise ValueError("野生动物发布路径不能是符号链接")
    if not path.exists():
        raise FileNotFoundError(f"找不到野生动物发布路径: {path}")
    if path.is_file():
        if path.name in (MANIFEST, "wildlife.json"):
            folder = path.parent
            if folder.is_symlink():
                raise ValueError("野生动物发布目录不能是符号链接")
            return folder
        raise ValueError("版本化野生动物发布需要发布目录或其中的 release.json")
    if not path.is_dir():
        raise ValueError("野生动物发布路径必须是目录")
    return path


def _check_origin_record(rec, label, *, allow_unknown=False):
    if not isinstance(rec, dict):
        raise ValueError(f"{label} must be an object")
    if "value" not in rec:
        raise ValueError(f"{label} missing 'value'")
    origin = rec.get("origin")
    valid = ORIGINS if allow_unknown else NON_UNKNOWN_ORIGINS
    if origin not in valid:
        raise ValueError(f"{label}.origin must be one of {valid}, got {origin!r}")
    ref = rec.get("source_ref")
    if not isinstance(ref, str) or not ref.strip():
        raise ValueError(f"{label}.source_ref must be a non-empty string")
    return rec


def _recompute_summary(coverage, cov_digest):
    """Deterministically recompute ``ab.wildlife.summary.v1`` from validated coverage."""
    origin_counts = Counter()
    by_behavior = Counter()
    aliases = 0
    for sp in coverage["species"].values():
        by_behavior[sp["behavior"]] += 1
        if sp["alias_of"] is not None:
            aliases += 1
        for rec in sp["fields"].values():
            origin_counts[rec["origin"]] += 1

    hunter_origins = Counter()
    for h in coverage["hunters"].values():
        for rec in h["fields"].values():
            hunter_origins[rec["origin"]] += 1

    map_origins = Counter()
    total_groups = 0
    rms_maps = 0
    table_maps = 0
    unmodeled_count = 0
    non_uniform_weight_groups = 0
    scaled_groups = 0
    resolved_include_files = 0
    for m in coverage["maps"].values():
        kind = m["source_kind"]
        if kind == "rms":
            rms_maps += 1
            resolved_include_files += len(m.get("resolved_includes", ()))
        elif kind == "table":
            table_maps += 1
        for g in m["groups"]:
            total_groups += 1
            for o in g["field_origins"].values():
                map_origins[o] += 1
            unmodeled_count += len(g["unmodeled_conditions"])
            sw_info = g.get("species_weights")
            if isinstance(sw_info, dict) and sw_info.get("exact_uniform") is False:
                non_uniform_weight_groups += 1
            if g.get("scaling"):
                scaled_groups += 1

    blocker_counts = Counter(b["code"] for b in coverage["blockers"])
    notice_counts = Counter(n.split(":", 1)[0] for n in coverage["notices"])
    sim_v = coverage["sim_verification"] or {}
    req_terrains = coverage["required_terrains"]
    cov_maps = coverage["maps"]
    covered_terrains = sum(1 for t in req_terrains if t in cov_maps)

    return dict(
        schema=SUMMARY_SCHEMA,
        build=coverage["build"],
        publishable=coverage["publishable"],
        version_matched=coverage["version_matched"],
        rules_binding_status=coverage["supplement_rules_binding"]["status"],
        calibrated=False,
        training_eligible=False,
        meaning=COVERAGE_MEANING,
        source_sha256=coverage["source_sha256"],
        dat_sha256=coverage["dat_sha256"],
        rules_sha256=coverage["rules_sha256"],
        supplement_sha256=coverage["supplement_sha256"],
        opening_sha256=coverage["opening_sha256"],
        wildlife_sha256=coverage["wildlife_sha256"],
        coverage_sha256=cov_digest,
        species_counts=dict(
            total=len(coverage["species"]),
            canonical=len(coverage["species"]) - aliases,
            aliases=aliases,
            by_behavior=dict(sorted(by_behavior.items())),
        ),
        field_origins={k: origin_counts[k] for k in ORIGINS},
        hunter_origins={k: hunter_origins[k] for k in ORIGINS},
        map_origins={k: map_origins[k] for k in ORIGINS},
        map_summary=dict(
            required_terrains=len(req_terrains),
            covered_terrains=covered_terrains,
            missing_terrains=len(coverage["missing_terrains"]),
            rms_sources=rms_maps,
            table_sources=table_maps,
            total_groups=total_groups,
            unmodeled_condition_entries=unmodeled_count,
            non_uniform_weight_groups=non_uniform_weight_groups,
            scaled_groups=scaled_groups,
            resolved_include_files=resolved_include_files,
        ),
        blocker_count=len(coverage["blockers"]),
        blocker_counts=dict(sorted(blocker_counts.items())),
        notice_counts=dict(sorted(notice_counts.items())),
        sim_verification=dict(
            available=bool(sim_v.get("available", False)),
            ok=bool(sim_v.get("ok", False)),
            terrains_checked=len(sim_v.get("terrains_checked", ())),
        ),
    )


def _safe_rel_posix(raw, label):
    if not isinstance(raw, str) or not raw or raw != raw.strip():
        raise ValueError(f"{label} must be a non-empty relative path")
    if any(ch in raw for ch in ("\x00", "\r", "\n", "\\")):
        raise ValueError(f"{label} contains illegal path characters")
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":"):
        raise ValueError(f"{label} must be a relative path")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts) or posixpath.normpath(raw) != raw:
        raise ValueError(f"{label} must be a normalized relative POSIX path")
    return raw


def _normalize_rms_target(raw, label):
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} must be a non-empty include target")
    name = raw.strip()
    if any(ch in name for ch in ("\x00", "\r", "\n")):
        raise ValueError(f"{label} contains illegal characters")
    if name.startswith(("/", "\\")) or (len(name) >= 2 and name[1] == ":"):
        raise ValueError(f"{label} must be a relative include path")
    slashed = name.replace("\\", "/")
    if ".." in slashed.split("/"):
        raise ValueError(f"{label} cannot traverse parent directories")
    norm = posixpath.normpath(slashed)
    if norm in ("", ".", "..") or norm.startswith("../"):
        raise ValueError(f"{label} is not a valid relative include path")
    return norm


def _strip_rms_comments(text):
    out, i, n = [], 0, len(text)
    while i < n:
        if text[i:i + 2] == "/*":
            end = text.find("*/", i + 2)
            if end < 0:
                raise ValueError("RMS 源文件存在未闭合 /* 注释")
            out.append("\n" * text[i:end + 2].count("\n"))
            i = end + 2
        elif text[i:i + 2] == "*/":
            raise ValueError("RMS 源文件存在多余 */ 注释结束符")
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _parse_rms_include_args(directive, rest, raw_line):
    if not rest or not rest[0].isspace():
        raise ValueError(f"畸形 {directive} 指令: {raw_line!r}")
    tail = rest.strip()
    if not tail:
        raise ValueError(f"{directive} 指令缺少目标文件: {raw_line!r}")
    if tail[0] in ('"', "'"):
        quote = tail[0]
        end = tail.find(quote, 1)
        if end < 0:
            raise ValueError(f"{directive} 指令引号未闭合: {raw_line!r}")
        target = tail[1:end]
        after = tail[end + 1:]
        if after and not after[0].isspace():
            raise ValueError(f"畸形 {directive} 指令: {raw_line!r}")
        extra = after.split()
    else:
        parts = tail.split()
        target = parts[0]
        extra = parts[1:]
    if not target or not target.strip():
        raise ValueError(f"{directive} 指令目标为空: {raw_line!r}")
    if directive == "#include":
        if extra:
            raise ValueError(f"#include 指令包含多余参数 {extra!r}")
        return target, None
    if len(extra) > 1 or (len(extra) == 1 and not _RMS_INT_RE.match(extra[0])):
        raise ValueError(f"畸形 #include_drs 指令: {raw_line!r}")
    return target, (int(extra[0]) if extra else None)


def _resolve_rms_include_path(target, includes_dir):
    if includes_dir is None:
        raise ValueError(f"未提供 includes_dir，无法核验 RMS 引用 {target!r}")
    base_raw = Path(includes_dir)
    if base_raw.is_symlink() or not base_raw.is_dir():
        raise ValueError("RMS includes_dir 必须是非符号链接目录")
    base = base_raw.resolve(strict=True)
    norm = _normalize_rms_target(target, "RMS include target")
    candidate = base
    for part in norm.split("/"):
        candidate = candidate / part
        if candidate.is_symlink():
            raise ValueError(f"RMS 引用 {target!r} 不能经过符号链接")
    resolved = candidate.resolve()
    if base not in resolved.parents or not resolved.is_file():
        raise ValueError(f"无法在 includes_dir 内解析 RMS 引用 {target!r}")
    return resolved, resolved.relative_to(base).as_posix()


def _scan_rms_includes(path, *, includes_dir=None, _stack=(), _display_name=None, _records=None):
    raw_path = Path(path)
    if raw_path.is_symlink() or not raw_path.is_file():
        raise ValueError("RMS 源文件必须是非符号链接普通文件")
    resolved = raw_path.resolve(strict=True)
    if resolved in _stack:
        raise ValueError(f"检测到循环 RMS 引用: {resolved.name}")
    raw = resolved.read_bytes()
    file_sha = sha256(raw).hexdigest()
    digests = {_display_name or resolved.name: file_sha}
    text = _strip_rms_comments(raw.decode("utf-8-sig"))
    records = _records if _records is not None else []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            m = re.match(r"^(#[A-Za-z0-9_]*)(.*)$", stripped)
            directive = m.group(1) if m else "#"
            rest = m.group(2) if m else stripped[1:]
            dlow = directive.lower()
            if dlow in _RMS_INCLUDE_DIRECTIVES:
                target, drs_id = _parse_rms_include_args(dlow, rest, stripped)
                inc_path, inc_rel = _resolve_rms_include_path(target, includes_dir)
                inc_digests, _ = _scan_rms_includes(
                    inc_path,
                    includes_dir=includes_dir,
                    _stack=(*_stack, resolved),
                    _display_name=inc_rel,
                    _records=records,
                )
                digests.update(inc_digests)
                rec = dict(
                    directive=dlow,
                    target=target,
                    resolved=inc_rel,
                    sha256=inc_digests[inc_rel],
                )
                if drs_id is not None:
                    rec["drs_id"] = drs_id
                records.append(rec)
                continue
            if directive in ("#const", "#define"):
                if rest and not rest[0].isspace():
                    raise ValueError(f"畸形 {directive} 指令: {stripped!r}")
                for extra_tok in _RMS_TOKEN_RE.findall(rest):
                    if extra_tok.startswith("#") and extra_tok != "#const":
                        raise ValueError(f"RMS 源文件存在不支持或错位的指令 {extra_tok!r}")
                continue
            raise ValueError(f"RMS 源文件存在不支持或未知指令 {directive!r}")
        for tok in _RMS_TOKEN_RE.findall(stripped):
            if tok.startswith("#") and tok != "#const":
                raise ValueError(f"RMS 源文件存在不支持或错位的指令 {tok!r}")
    return digests, records


def _verify_rms_sources(cov_maps, rms_sources):
    """Independently hash and recursively scan raw ``.rms`` files and includes against ``cov_maps``."""
    rms_terrains = {t for t, m in cov_maps.items() if m["source_kind"] == "rms"}
    if not isinstance(rms_sources, dict):
        raise ValueError("rms_sources must map terrain names to RMS source descriptors or file paths")
    if set(rms_sources) != rms_terrains:
        raise ValueError(
            f"rms_sources terrains {sorted(rms_sources)} must match RMS terrains {sorted(rms_terrains)}"
        )
    for terrain in sorted(rms_terrains):
        m_entry = cov_maps[terrain]
        spec = rms_sources[terrain]
        if isinstance(spec, (str, Path)):
            rms_path = Path(spec)
            inc_dir = None
        elif isinstance(spec, dict):
            _keys(spec, ("path", "includes_dir"), f"rms_sources.{terrain}")
            if "path" not in spec or spec["path"] is None:
                raise ValueError(f"rms_sources.{terrain} requires path")
            rms_path = Path(spec["path"])
            inc_dir = Path(spec["includes_dir"]) if spec.get("includes_dir") is not None else None
        else:
            raise ValueError(f"rms_sources.{terrain} must be a path or {{path, includes_dir}} mapping")
        if rms_path.is_symlink() or not rms_path.is_file():
            raise ValueError(f"rms_sources.{terrain} path must be a regular non-symlink file")
        if rms_path.name != m_entry["source_name"]:
            raise ValueError(
                f"rms_sources.{terrain} filename {rms_path.name!r} disagrees with coverage source_name {m_entry['source_name']!r}"
            )
        raw_sha = sha256(rms_path.read_bytes()).hexdigest()
        if raw_sha != m_entry["source_sha256"]:
            raise ValueError(f"rms_sources.{terrain} SHA-256 disagrees with coverage source_sha256 (摘要不符)")
        actual_digests, actual_includes = _scan_rms_includes(rms_path, includes_dir=inc_dir)
        if not _strict_equal(actual_digests, m_entry["file_digests"]):
            raise ValueError(
                f"rms_sources.{terrain} 实际文件映射 file_digests 与发布报告不符，可能隐匿外部引用 (引用完整性不符)"
            )
        if not _strict_equal(actual_includes, m_entry["resolved_includes"]):
            raise ValueError(
                f"rms_sources.{terrain} 实际解析引用 resolved_includes 与发布报告不符 (引用完整性不符)"
            )


def _validate_coverage_and_summary(meta, wildlife_doc, coverage, summary, *, species):
    build = meta["build"]
    rules_sha = meta["rules_sha256"]
    source_sha = meta["source_sha256"]
    dat_sha = meta["dat_sha256"]
    wildlife_sha = meta["wildlife_sha256"]

    _keys(coverage, _COVERAGE_KEYS, "wildlife.coverage.json")
    if set(coverage) != _COVERAGE_KEYS:
        missing = sorted(_COVERAGE_KEYS - set(coverage))
        raise ValueError(f"wildlife.coverage.json missing required fields: {missing}")
    if coverage["schema"] != COVERAGE_SCHEMA:
        raise ValueError(f"wildlife.coverage.json schema must be {COVERAGE_SCHEMA}")
    _check_unqualified(coverage, "wildlife.coverage.json")
    if type(coverage["build"]) is not int or coverage["build"] != build:
        raise ValueError("wildlife.coverage.json build does not match release.json")
    if coverage["publishable"] is not True or coverage["version_matched"] is not True:
        raise ValueError("wildlife.coverage.json must be publishable=true and version_matched=true (未发布/未匹配草稿)")
    if coverage["meaning"] != COVERAGE_MEANING:
        raise ValueError(f"wildlife.coverage.json meaning must be {COVERAGE_MEANING!r}")
    if type(coverage["blockers"]) is not list or coverage["blockers"] != []:
        raise ValueError("wildlife.coverage.json still has unresolved blockers")
    if type(coverage["missing_terrains"]) is not list or coverage["missing_terrains"] != []:
        raise ValueError("wildlife.coverage.json has missing required terrains")
    notices = coverage["notices"]
    if type(notices) is not list or any(not isinstance(n, str) or not n.strip() for n in notices):
        raise ValueError("wildlife.coverage.json notices must be a list of non-empty strings")

    req_terrains = coverage["required_terrains"]
    if (
        type(req_terrains) is not list
        or not req_terrains
        or any(not isinstance(t, str) or t not in _VALID_TERRAINS for t in req_terrains)
        or len(set(req_terrains)) != len(req_terrains)
    ):
        raise ValueError("wildlife.coverage.json requires a non-empty unique required_terrains list of valid terrains")

    for field, expected in (
        ("rules_sha256", rules_sha),
        ("supplement_rules_sha256", rules_sha),
        ("source_sha256", source_sha),
        ("dat_sha256", dat_sha),
        ("wildlife_sha256", wildlife_sha),
    ):
        if coverage[field] != expected:
            raise ValueError(f"wildlife.coverage.json {field} does not match release.json")
    for field in ("supplement_sha256", "bindings_sha256"):
        if not _hex64(coverage[field]):
            raise ValueError(f"wildlife.coverage.json {field} must be 64 lowercase hex chars")
    if coverage["opening_sha256"] is not None and not _hex64(coverage["opening_sha256"]):
        raise ValueError("wildlife.coverage.json opening_sha256 must be null or 64 lowercase hex chars")

    binding = coverage["supplement_rules_binding"]
    if not isinstance(binding, dict) or set(binding) != _SUPPLEMENT_BINDING_KEYS:
        raise ValueError("wildlife.coverage.json requires a complete supplement_rules_binding object")
    if (
        binding["status"] != "matched"
        or binding["matched"] is not True
        or binding["supplement_rules_sha256"] != rules_sha
        or binding["target_rules_sha256"] != rules_sha
    ):
        raise ValueError("wildlife.coverage.json supplement_rules_binding is not matched")

    cov_species = coverage["species"]
    if not isinstance(cov_species, dict) or not cov_species:
        raise ValueError("wildlife.coverage.json requires non-empty species audit")
    if set(cov_species) != set(wildlife_doc["species"]):
        raise ValueError("wildlife.coverage.json species keys disagree with wildlife.json")
    for sp_name, sp_audit in cov_species.items():
        if not isinstance(sp_audit, dict):
            raise ValueError(f"wildlife.coverage.json species.{sp_name} must be an object")
        sp_obj = species[sp_name]
        behavior = sp_audit.get("behavior")
        if behavior not in NEEDS or behavior != sp_obj.behavior:
            raise ValueError(f"wildlife.coverage.json species.{sp_name}.behavior disagrees with wildlife.json")
        raw_row = wildlife_doc["species"][sp_name]
        is_alias = "as" in raw_row
        expected_alias = raw_row["as"] if is_alias else None
        if sp_audit.get("alias_of") != expected_alias:
            raise ValueError(f"wildlife.coverage.json species.{sp_name}.alias_of disagrees with wildlife.json")
        if is_alias and "alias_resolution" in sp_audit:
            ares = sp_audit["alias_resolution"]
            if (
                not isinstance(ares, dict)
                or ares.get("canonical") != expected_alias
                or ares.get("exported_as_alias") is not True
                or ares.get("origin") not in NON_UNKNOWN_ORIGINS
            ):
                raise ValueError(f"wildlife.coverage.json species.{sp_name}.alias_resolution is invalid")
        sp_fields = sp_audit.get("fields")
        if not isinstance(sp_fields, dict) or not sp_fields:
            raise ValueError(f"wildlife.coverage.json species.{sp_name}.fields must be a non-empty object")
        required_f, optional_f = NEEDS[behavior]
        allowed_f = set(required_f) | set(optional_f)
        if extra_f := set(sp_fields) - allowed_f:
            raise ValueError(f"wildlife.coverage.json species.{sp_name}.fields has unknown keys: {sorted(extra_f)}")
        ref_row = wildlife_doc["species"][expected_alias] if is_alias else raw_row
        float_tol = 1e-6 if is_alias else 0.0
        for fname in required_f:
            if fname not in sp_fields:
                raise ValueError(f"wildlife.coverage.json species.{sp_name}.fields missing required field {fname!r}")
            rec = _check_origin_record(
                sp_fields[fname],
                f"wildlife.coverage.json species.{sp_name}.fields.{fname}",
                allow_unknown=False,
            )
            if not _strict_num_equal(rec["value"], ref_row[fname], require_int=(fname == "food"), tol=float_tol):
                raise ValueError(
                    f"wildlife.coverage.json species.{sp_name}.fields.{fname}.value disagrees with wildlife.json"
                )
        for fname in optional_f:
            if fname in ref_row:
                if fname not in sp_fields:
                    raise ValueError(
                        f"wildlife.coverage.json species.{sp_name}.fields missing exported field {fname!r}"
                    )
                rec = _check_origin_record(
                    sp_fields[fname],
                    f"wildlife.coverage.json species.{sp_name}.fields.{fname}",
                    allow_unknown=False,
                )
                if not _strict_num_equal(rec["value"], ref_row[fname], tol=float_tol):
                    raise ValueError(
                        f"wildlife.coverage.json species.{sp_name}.fields.{fname}.value disagrees with wildlife.json"
                    )
            elif fname in sp_fields:
                rec = _check_origin_record(
                    sp_fields[fname],
                    f"wildlife.coverage.json species.{sp_name}.fields.{fname}",
                    allow_unknown=True,
                )
                if rec["origin"] != "unknown" or rec["value"] is not None:
                    raise ValueError(
                        f"wildlife.coverage.json unexported optional field {sp_name}.{fname} must have origin='unknown' and value=null"
                    )

    cov_hunters = coverage["hunters"]
    if not isinstance(cov_hunters, dict) or set(cov_hunters) != set(wildlife_doc["hunters"]):
        raise ValueError("wildlife.coverage.json hunters keys disagree with wildlife.json")
    for hname, haudit in cov_hunters.items():
        if not isinstance(haudit, dict):
            raise ValueError(f"wildlife.coverage.json hunters.{hname} must be an object")
        hfields = haudit.get("fields")
        if not isinstance(hfields, dict) or not hfields:
            raise ValueError(f"wildlife.coverage.json hunters.{hname}.fields must be a non-empty object")
        if extra_hf := set(hfields) - {"range", "damage", "reload"}:
            raise ValueError(f"wildlife.coverage.json hunters.{hname}.fields has unknown keys: {sorted(extra_hf)}")
        hrow = wildlife_doc["hunters"][hname]
        for hkey, hval in hrow.items():
            if hkey not in hfields:
                raise ValueError(f"wildlife.coverage.json hunters.{hname}.fields missing {hkey!r}")
            rec = _check_origin_record(
                hfields[hkey],
                f"wildlife.coverage.json hunters.{hname}.fields.{hkey}",
                allow_unknown=False,
            )
            if not _strict_num_equal(rec["value"], hval):
                raise ValueError(
                    f"wildlife.coverage.json hunters.{hname}.fields.{hkey}.value disagrees with wildlife.json"
                )
        for hkey, rec in hfields.items():
            _check_origin_record(
                rec,
                f"wildlife.coverage.json hunters.{hname}.fields.{hkey}",
                allow_unknown=False,
            )

    if not isinstance(coverage["harvest_checks"], dict) or any(
        not isinstance(v, dict) for v in coverage["harvest_checks"].values()
    ):
        raise ValueError("wildlife.coverage.json harvest_checks must map roles to objects")

    cov_maps = coverage["maps"]
    if not isinstance(cov_maps, dict) or not cov_maps:
        raise ValueError("wildlife.coverage.json requires non-empty maps audit")
    if invalid_map_keys := set(cov_maps) - _VALID_TERRAINS:
        raise ValueError(f"wildlife.coverage.json maps contains unsupported terrains: {sorted(invalid_map_keys)}")
    missing_map_evidence = [t for t in req_terrains if t not in cov_maps]
    if missing_map_evidence:
        raise ValueError(
            f"wildlife.coverage.json maps missing required terrain evidence: {missing_map_evidence}"
        )

    wildlife_groups = wildlife_doc["groups"]
    for idx, g in enumerate(wildlife_groups):
        if g.get("terrains") is not None:
            for t in g["terrains"]:
                if t not in _VALID_TERRAINS or t not in cov_maps:
                    raise ValueError(f"wildlife.json groups[{idx}] references unaudited terrain {t!r}")

    for terrain, m_entry in cov_maps.items():
        if not isinstance(m_entry, dict):
            raise ValueError(f"wildlife.coverage.json maps.{terrain} must be an object")
        if "error" in m_entry or m_entry.get("status") == "error":
            raise ValueError(f"wildlife.coverage.json maps.{terrain} contains an error status")
        if m_entry.get("terrain") != terrain:
            raise ValueError(f"wildlife.coverage.json maps.{terrain}.terrain disagrees with key {terrain!r}")
        src_kind = m_entry.get("source_kind")
        if src_kind not in _MAP_SOURCE_KINDS:
            raise ValueError(f"wildlife.coverage.json maps.{terrain}.source_kind must be one of {sorted(_MAP_SOURCE_KINDS)}")
        src_name = m_entry.get("source_name")
        if not isinstance(src_name, str) or not src_name.strip():
            raise ValueError(f"wildlife.coverage.json maps.{terrain}.source_name must be a non-empty string")
        src_sha = m_entry.get("source_sha256")
        if not _hex64(src_sha):
            raise ValueError(f"wildlife.coverage.json maps.{terrain}.source_sha256 must be 64 lowercase hex chars")
        if src_kind == "table":
            _keys(m_entry, _TABLE_MAP_KEYS, f"wildlife.coverage.json maps.{terrain}")
            if set(m_entry) != _TABLE_MAP_KEYS:
                missing = sorted(_TABLE_MAP_KEYS - set(m_entry))
                raise ValueError(f"wildlife.coverage.json maps.{terrain} missing required table fields: {missing}")
            ev = m_entry["evidence"]
            if not isinstance(ev, str) or not ev.strip():
                raise ValueError(f"wildlife.coverage.json maps.{terrain}.evidence must be a non-empty string")
        else:
            _keys(m_entry, _RMS_MAP_KEYS, f"wildlife.coverage.json maps.{terrain}")
            if set(m_entry) != _RMS_MAP_KEYS:
                missing = sorted(_RMS_MAP_KEYS - set(m_entry))
                raise ValueError(
                    f"wildlife.coverage.json maps.{terrain} missing required RMS reference integrity fields: {missing}"
                )
            _safe_rel_posix(src_name, f"wildlife.coverage.json maps.{terrain}.source_name")
            if type(m_entry["blockers"]) is not list or m_entry["blockers"] != []:
                raise ValueError(f"wildlife.coverage.json maps.{terrain} still has unresolved blockers")
            rdef = m_entry["resolved_defines"]
            if not isinstance(rdef, dict) or any(
                not isinstance(k, str) or not k.strip() or type(v) is not bool for k, v in rdef.items()
            ):
                raise ValueError(f"wildlife.coverage.json maps.{terrain}.resolved_defines must map flags to booleans")
            nw = m_entry["neutral_wildlife"]
            if type(nw) is not list or any(not isinstance(item, dict) for item in nw):
                raise ValueError(f"wildlife.coverage.json maps.{terrain}.neutral_wildlife must be a list of objects")
            nwo = m_entry["non_wildlife_objects"]
            if type(nwo) is not int or nwo < 0:
                raise ValueError(f"wildlife.coverage.json maps.{terrain}.non_wildlife_objects must be a non-negative integer")

            fdig = m_entry["file_digests"]
            if not isinstance(fdig, dict) or not fdig:
                raise ValueError(f"wildlife.coverage.json maps.{terrain}.file_digests must be a non-empty mapping")
            for fkey, fval in fdig.items():
                _safe_rel_posix(fkey, f"wildlife.coverage.json maps.{terrain}.file_digests key")
                if not _hex64(fval):
                    raise ValueError(f"wildlife.coverage.json maps.{terrain}.file_digests[{fkey!r}] must be 64 lowercase hex chars")
            if fdig.get(src_name) != src_sha:
                raise ValueError(
                    f"wildlife.coverage.json maps.{terrain}.file_digests[{src_name!r}] does not match source_sha256"
                )

            rinc = m_entry["resolved_includes"]
            if type(rinc) is not list:
                raise ValueError(f"wildlife.coverage.json maps.{terrain}.resolved_includes must be a list")
            seen_includes = {}
            for inc_idx, inc in enumerate(rinc):
                inc_label = f"wildlife.coverage.json maps.{terrain}.resolved_includes[{inc_idx}]"
                _keys(inc, _RMS_INCLUDE_KEYS, inc_label)
                if not (_RMS_INCLUDE_REQUIRED_KEYS <= set(inc)):
                    missing_inc = sorted(_RMS_INCLUDE_REQUIRED_KEYS - set(inc))
                    raise ValueError(f"{inc_label} missing required fields: {missing_inc}")
                directive = inc["directive"]
                if directive not in _RMS_INCLUDE_DIRECTIVES:
                    raise ValueError(f"{inc_label}.directive must be one of {sorted(_RMS_INCLUDE_DIRECTIVES)}")
                if "drs_id" in inc:
                    if directive != "#include_drs" or type(inc["drs_id"]) is not int:
                        raise ValueError(f"{inc_label}.drs_id requires directive='#include_drs' and an integer value")
                resolved_rel = _safe_rel_posix(inc["resolved"], f"{inc_label}.resolved")
                norm_target = _normalize_rms_target(inc["target"], f"{inc_label}.target")
                if norm_target != resolved_rel:
                    raise ValueError(
                        f"{inc_label}.target {inc['target']!r} disagrees with resolved path {resolved_rel!r}"
                    )
                if resolved_rel == src_name:
                    raise ValueError(f"{inc_label}.resolved cannot collide with root source_name {src_name!r}")
                inc_sha = inc["sha256"]
                if not _hex64(inc_sha):
                    raise ValueError(f"{inc_label}.sha256 must be 64 lowercase hex chars")
                if resolved_rel not in fdig:
                    raise ValueError(f"{inc_label}.resolved {resolved_rel!r} is missing from file_digests")
                if fdig[resolved_rel] != inc_sha:
                    raise ValueError(f"{inc_label}.sha256 disagrees with file_digests[{resolved_rel!r}] (摘要不符)")
                if resolved_rel in seen_includes and seen_includes[resolved_rel] != inc_sha:
                    raise ValueError(f"{inc_label}.sha256 conflicts with earlier include digest for {resolved_rel!r}")
                seen_includes[resolved_rel] = inc_sha

            expected_files = {src_name, *seen_includes}
            if set(fdig) != expected_files:
                raise ValueError(
                    f"wildlife.coverage.json maps.{terrain}.file_digests keys {sorted(fdig)} "
                    f"do not match root + resolved_includes {sorted(expected_files)} (引用完整性不符)"
                )

        m_notices = m_entry["notices"]
        if type(m_notices) is not list or any(not isinstance(n, str) or not n.strip() for n in m_notices):
            raise ValueError(f"wildlife.coverage.json maps.{terrain}.notices must be a list of non-empty strings")
        if src_kind == "rms":
            for notice in m_notices:
                if notice.strip().lower().startswith(_RMS_BAD_NOTICE_PREFIXES):
                    raise ValueError(
                        f"wildlife.coverage.json maps.{terrain}.notices reports unverified external dependency: {notice!r}"
                    )

        m_groups = m_entry["groups"]
        if type(m_groups) is not list:
            raise ValueError(f"wildlife.coverage.json maps.{terrain}.groups must be a list")
        actual_t_groups = []
        for g_idx, g_item in enumerate(m_groups):
            g_label = f"wildlife.coverage.json maps.{terrain}.groups[{g_idx}]"
            if not isinstance(g_item, dict):
                raise ValueError(f"{g_label} must be an object")
            expected_g_keys = _RMS_GROUP_AUDIT_KEYS if src_kind == "rms" else _TABLE_GROUP_AUDIT_KEYS
            _keys(g_item, expected_g_keys, g_label)
            if set(g_item) != expected_g_keys:
                missing_gk = sorted(expected_g_keys - set(g_item))
                raise ValueError(f"{g_label} missing required fields: {missing_gk}")
            g_doc = g_item["group"]
            if not isinstance(g_doc, dict):
                raise ValueError(f"{g_label}.group must be an object")
            _groups({"groups": [g_doc]}, species)
            if g_doc.get("terrains") is not None and terrain not in g_doc["terrains"]:
                raise ValueError(f"{g_label} does not apply to terrain {terrain!r}")
            g_ref = g_item["source_ref"]
            if not isinstance(g_ref, str) or not g_ref.strip():
                raise ValueError(f"{g_label}.source_ref must be non-empty")
            if g_item["source_sha256"] != src_sha:
                raise ValueError(f"{g_label}.source_sha256 disagrees with maps.{terrain}.source_sha256 (摘要不符)")
            if src_kind == "rms":
                prefix = f"rms:{terrain}:{src_name}:"
                if not g_ref.startswith(prefix):
                    raise ValueError(f"{g_label}.source_ref must start with {prefix!r}")
                target_part, sep, idx_part = g_ref[len(prefix):].rpartition("#")
                if (
                    not sep
                    or not target_part
                    or any(ch.isspace() for ch in target_part)
                    or not (idx_part.isascii() and idx_part.isdigit() and str(int(idx_part)) == idx_part)
                ):
                    raise ValueError(f"{g_label}.source_ref is malformed for an RMS group: {g_ref!r}")
                uids = g_item["unit_ids"]
                if (
                    type(uids) is not list
                    or not uids
                    or any(type(u) is not int or u <= 0 for u in uids)
                    or len(set(uids)) != len(uids)
                ):
                    raise ValueError(f"{g_label}.unit_ids must be a non-empty list of unique positive integers")
                sw_info = g_item["species_weights"]
                if not isinstance(sw_info, dict) or type(sw_info.get("exact_uniform")) is not bool:
                    raise ValueError(f"{g_label}.species_weights must be an object with boolean exact_uniform")
                if g_item["scaling"] is not None and not isinstance(g_item["scaling"], dict):
                    raise ValueError(f"{g_label}.scaling must be null or an object")
                req_origin_keys = {"species", "count", "distance", "spread", "repeats"}
            else:
                expected_ref = f"table:{terrain}:{src_name}#{g_idx}"
                if g_ref != expected_ref:
                    raise ValueError(f"{g_label}.source_ref must be {expected_ref!r}, got {g_ref!r}")
                req_origin_keys = {"species", "count", "distance", "spread"}
            f_origins = g_item["field_origins"]
            if (
                not isinstance(f_origins, dict)
                or not req_origin_keys <= set(f_origins)
                or set(f_origins) - _GROUP_KEYS
                or any(v not in NON_UNKNOWN_ORIGINS for v in f_origins.values())
            ):
                raise ValueError(f"{g_label}.field_origins has missing or invalid origins")
            unm = g_item["unmodeled_conditions"]
            if type(unm) is not list or any(not isinstance(c, str) for c in unm):
                raise ValueError(f"{g_label}.unmodeled_conditions must be a list of strings")
            actual_t_groups.append(g_doc)

        expected_t_groups = [
            g for g in wildlife_groups if g.get("terrains") is None or terrain in g["terrains"]
        ]
        if not _strict_equal(actual_t_groups, expected_t_groups):
            raise ValueError(
                f"wildlife.coverage.json maps.{terrain}.groups disagrees with wildlife.json groups"
            )

    sim_v = coverage["sim_verification"]
    if sim_v is not None:
        if not isinstance(sim_v, dict):
            raise ValueError("wildlife.coverage.json sim_verification must be null or an object")
        avail = sim_v.get("available")
        ok = sim_v.get("ok")
        if type(avail) is not bool or type(ok) is not bool:
            raise ValueError("wildlife.coverage.json sim_verification requires boolean available and ok")
        if avail and not ok:
            raise ValueError("wildlife.coverage.json sim_verification failed (ok=false)")
        if not avail and ok:
            raise ValueError("wildlife.coverage.json sim_verification cannot be ok=true when available=false")
        if "terrains_checked" in sim_v and type(sim_v["terrains_checked"]) is not list:
            raise ValueError("wildlife.coverage.json sim_verification.terrains_checked must be a list")
        if "rules_fingerprint" in sim_v and sim_v["rules_fingerprint"] != rules_sha:
            raise ValueError("wildlife.coverage.json sim_verification.rules_fingerprint disagrees with release.json")
        if "wildlife_sha256" in sim_v and sim_v["wildlife_sha256"] != wildlife_sha:
            raise ValueError("wildlife.coverage.json sim_verification.wildlife_sha256 disagrees with release.json")

    cov_digest = digest(coverage)
    if summary.get("schema") != SUMMARY_SCHEMA:
        raise ValueError(f"wildlife.summary.json schema must be {SUMMARY_SCHEMA}")
    _check_unqualified(summary, "wildlife.summary.json")
    expected_summary = _recompute_summary(coverage, cov_digest)
    if not _strict_equal(summary, expected_summary):
        raise ValueError("wildlife.summary.json disagrees with wildlife.coverage.json (摘要交叉校验失败)")
    return cov_digest


def load_release(source, *, rules, pin=None, require_verified=True, rms_sources=None) -> WildlifeRelease:
    """Load and verify a write-once converter wildlife release directory (``ab.release.wildlife.v1``).

    Checks exact file membership, symlink absence, strict JSON, raw file SHA-256 digests,
    coverage/summary semantic completeness and cross-checks (including RMS ``file_digests``
    and ``resolved_includes`` integrity), ``calibrated=false`` / ``training_eligible=false``,
    and rule fingerprint binding. When ``rms_sources`` is supplied, also hashes and scans
    every raw ``.rms`` file and recursive include against the report. Only marks
    ``verified=True`` when the release digests match ``pin`` or
    ``converted.WILDLIFE_DIGESTS[rules.fingerprint]``.
    """
    from . import converted

    if not isinstance(rules, Rules):
        raise TypeError("expected Rules to verify a wildlife release")
    folder = _release_folder(source)
    entries = list(folder.iterdir())
    if any(p.is_symlink() or not p.is_file() for p in entries):
        raise ValueError("野生动物发布目录包含符号链接或非普通文件")
    names = {p.name for p in entries}
    if MANIFEST not in names:
        raise ValueError("野生动物发布目录缺少 release.json 清单")
    if names != {MANIFEST, *RELEASE_FILES}:
        raise ValueError("野生动物发布目录文件清单不完整或包含未登记文件")

    manifest_raw = (folder / MANIFEST).read_bytes()
    release_sha = sha256(manifest_raw).hexdigest()
    meta = _strict_loads(manifest_raw, MANIFEST)
    _keys(meta, _RELEASE_META_KEYS, MANIFEST)
    if set(meta) != _RELEASE_META_KEYS:
        missing = sorted(_RELEASE_META_KEYS - set(meta))
        raise ValueError(f"{MANIFEST} missing required fields: {missing}")
    if meta["schema"] != RELEASE_SCHEMA:
        raise ValueError(f"{MANIFEST} schema must be {RELEASE_SCHEMA}")
    _check_unqualified(meta, MANIFEST)
    build = meta["build"]
    if type(build) is not int or build <= 0:
        raise ValueError(f"{MANIFEST} build must be a positive integer")
    for field in ("rules_sha256", "source_sha256", "dat_sha256", "wildlife_sha256"):
        if not _hex64(meta[field]):
            raise ValueError(f"{MANIFEST} {field} must be 64 lowercase hex chars")
    files_map = meta["files"]
    if not isinstance(files_map, dict) or set(files_map) != RELEASE_FILES:
        raise ValueError(f"{MANIFEST} files must list exactly {sorted(RELEASE_FILES)}")

    file_hashes = {}
    parsed_docs = {}
    for fname in sorted(RELEASE_FILES):
        expected_hash = files_map[fname]
        if not _hex64(expected_hash):
            raise ValueError(f"{MANIFEST} files[{fname!r}] must be 64 lowercase hex chars")
        raw = (folder / fname).read_bytes()
        actual_hash = sha256(raw).hexdigest()
        if actual_hash != expected_hash:
            raise ValueError(f"野生动物发布文件 {fname} 摘要校验失败，文件可能已被修改 (摘要不符)")
        file_hashes[fname] = actual_hash
        parsed_docs[fname] = _strict_loads(raw, fname)

    wildlife_doc = parsed_docs["wildlife.json"]
    coverage = parsed_docs["wildlife.coverage.json"]
    summary = parsed_docs["wildlife.summary.json"]

    _keys(wildlife_doc, _PROFILE_KEYS, "wildlife profile")
    if set(wildlife_doc) != _PROFILE_KEYS:
        missing = sorted(_PROFILE_KEYS - set(wildlife_doc))
        raise ValueError(f"wildlife.json missing required fields: {missing}")
    origin = _provenance(wildlife_doc["provenance"])
    if origin["kind"] != "converted":
        raise ValueError("版本化发布档的 provenance.kind 必须为 converted")
    if "release" in origin or "opening" in origin:
        raise ValueError("原始发布文件 wildlife.json 不得预填 provenance.release 或 provenance.opening")
    if origin.get("build") != str(build):
        raise ValueError("wildlife.json provenance.build 与 release.json 不一致")
    if origin["rules_sha256"] != meta["rules_sha256"]:
        raise ValueError("wildlife.json provenance.rules_sha256 与 release.json 不一致 (规则指纹不符)")
    if meta["rules_sha256"] != rules.fingerprint:
        raise ValueError(
            f"野生动物发布档规则指纹 {meta['rules_sha256']} 与当前规则指纹 {rules.fingerprint} 不符 (规则指纹不符)"
        )
    actual_wildlife_sha = digest(wildlife_doc)
    if actual_wildlife_sha != meta["wildlife_sha256"]:
        raise ValueError("wildlife.json 内容摘要与 release.json wildlife_sha256 不符 (摘要不符)")

    species, hunters = parse({k: v for k, v in wildlife_doc.items() if k in _RUNTIME_CONFIG_KEYS})
    for hname in hunters:
        rspec = rules.types.get(hname)
        if rspec is None or "food" not in rspec.gathers or rspec.medium != "land":
            raise ValueError(f"wildlife.json hunter {hname!r} is not a land food gatherer in bound rules")
    raw_sources = wildlife_doc["sources"]
    if not isinstance(raw_sources, dict):
        raise ValueError("wildlife.json sources must be an object")
    canonical_food = {
        sp.kind for sp in species.values() if sp.name == sp.kind and sp.behavior != "predator"
    }
    if set(raw_sources) != canonical_food or any(
        not isinstance(v, str) or not v.strip() for v in raw_sources.values()
    ):
        raise ValueError("wildlife.json sources must map every canonical non-predator species to a harvest source")
    raw_replaces = wildlife_doc["replaces"]
    if (
        type(raw_replaces) is not list
        or any(not isinstance(s, str) or not s.strip() for s in raw_replaces)
        or len(set(raw_replaces)) != len(raw_replaces)
    ):
        raise ValueError("wildlife.json replaces must be a list of unique non-empty harvest source names")
    raw_groups = wildlife_doc["groups"]
    if type(raw_groups) is not list or not raw_groups:
        raise ValueError("wildlife.json groups must be a non-empty list")
    _groups({"groups": raw_groups}, species)

    coverage_sha = _validate_coverage_and_summary(meta, wildlife_doc, coverage, summary, species=species)
    has_rms = any(m["source_kind"] == "rms" for m in coverage["maps"].values())
    if rms_sources is not None:
        _verify_rms_sources(coverage["maps"], rms_sources)
        observed_rms_audit = "source_verified" if has_rms else "table_only"
        rms_checked = has_rms
    else:
        observed_rms_audit = "report_only" if has_rms else "table_only"
        rms_checked = False

    base_config_sha = _base_config_digest(wildlife_doc)
    groups_sha = digest(raw_groups)
    sources_sha = digest(raw_sources)
    replaces_sha = digest(raw_replaces)
    cov_opening_sha = coverage["opening_sha256"]

    expected_pin = pin if pin is not None else converted.wildlife_pin(rules.fingerprint)
    rms_audit = observed_rms_audit
    is_verified = False
    if expected_pin is not None:
        if not isinstance(expected_pin, converted.WildlifePin):
            raise TypeError("expected WildlifePin")
        pin_checks = (
            ("rules_sha256", meta["rules_sha256"], expected_pin.rules_sha256),
            ("build", build, expected_pin.build),
            ("release_sha256", release_sha, expected_pin.release_sha256),
            ("wildlife_sha256", actual_wildlife_sha, expected_pin.wildlife_sha256),
            ("wildlife_file_sha256", file_hashes["wildlife.json"], expected_pin.wildlife_file_sha256),
            ("coverage_sha256", coverage_sha, expected_pin.coverage_sha256),
            ("coverage_file_sha256", file_hashes["wildlife.coverage.json"], expected_pin.coverage_file_sha256),
            ("summary_file_sha256", file_hashes["wildlife.summary.json"], expected_pin.summary_file_sha256),
            ("dat_sha256", meta["dat_sha256"], expected_pin.dat_sha256),
            ("source_sha256", meta["source_sha256"], expected_pin.source_sha256),
            ("config_sha256", base_config_sha, expected_pin.config_sha256),
            ("groups_sha256", groups_sha, expected_pin.groups_sha256),
            ("sources_sha256", sources_sha, expected_pin.sources_sha256),
            ("replaces_sha256", replaces_sha, expected_pin.replaces_sha256),
        )
        for field, actual, expected in pin_checks:
            if actual != expected:
                raise ValueError(f"野生动物发布档 {field} 与已核验固定摘要不符 (摘要不符)")
        if cov_opening_sha is not None and expected_pin.opening_sha256 is not None and cov_opening_sha != expected_pin.opening_sha256:
            raise ValueError("野生动物发布档 opening_sha256 与已核验固定摘要不符 (摘要不符)")
        if not has_rms and expected_pin.rms_reference_audit != "table_only":
            raise ValueError("table 来源发布档的固定摘要 rms_reference_audit 必须为 'table_only'")
        if has_rms and expected_pin.rms_reference_audit == "table_only":
            raise ValueError("包含 RMS 来源的发布档不能匹配 rms_reference_audit='table_only' 的固定摘要")
        if not has_rms:
            rms_audit = "table_only"
            is_verified = True
        elif expected_pin.rms_reference_audit == "source_verified":
            rms_audit = "source_verified"
            is_verified = True
        else:
            rms_audit = observed_rms_audit
            is_verified = False
            if require_verified:
                raise ValueError(
                    "该野生动物固定摘要的 RMS 引用仅经过自封报告核对 (report_only)，"
                    "未独立核验原始 RMS 源文件，资格受限不能作为已核验发布档启用 (RMS 引用审核受限)"
                )
    elif require_verified:
        raise ValueError(
            "未核验的野生动物发布档：当前规则没有已核验的固定摘要，候选版本不会静默启用 (未核验发布档)"
        )

    rel_obj = WildlifeRelease(
        profile=deepcopy(wildlife_doc),
        build=build,
        rules_sha256=meta["rules_sha256"],
        release_sha256=release_sha,
        wildlife_sha256=actual_wildlife_sha,
        wildlife_file_sha256=file_hashes["wildlife.json"],
        coverage_sha256=coverage_sha,
        coverage_file_sha256=file_hashes["wildlife.coverage.json"],
        summary_file_sha256=file_hashes["wildlife.summary.json"],
        dat_sha256=meta["dat_sha256"],
        source_sha256=meta["source_sha256"],
        config_sha256=base_config_sha,
        groups_sha256=groups_sha,
        sources_sha256=sources_sha,
        replaces_sha256=replaces_sha,
        verified=is_verified,
        opening_sha256=cov_opening_sha,
        rms_reference_audit=rms_audit,
        rms_sources_verified=rms_checked,
        calibrated=False,
        training_eligible=False,
        summary=deepcopy(summary),
    )
    if is_verified:
        rel_obj.profile["provenance"]["release"] = _build_release_binding(rel_obj)
    return rel_obj


def resolve(source=None, *, rules=None, require_verified=False, allow_demo=True, root=None) -> ResolvedWildlife:
    """Unified wildlife selector for CLI, setup, preflight, batch, session, and Studio.

    - ``None``, ``DEMO_FLAG``, ``"demo"``, or ``"illustrative"`` selects the bundled demo
      profile (``verified=False``) when ``allow_demo=True``.
    - ``"converted"`` requires a verified versioned release from ``AOE2_WILDLIFE_DIR``
      or a pinned directory bound to ``rules.fingerprint``.
    - A release directory (or ``release.json`` / ``wildlife.json`` beside ``release.json``)
      always runs full release manifest/coverage/digest verification and rejects unverified
      releases.
    - Any full profile carrying ``provenance.release`` (whether in-memory, resolved, or file)
      is verified in full against ``wildlife_sha256``, ``groups_sha256``, ``sources_sha256``,
      and ``replaces_sha256``.
    - Empty/whitespace paths are always rejected.
    """
    from . import converted

    if isinstance(source, ResolvedWildlife):
        doc = deepcopy(source.profile)
        origin, is_verified = _verify_full_profile(
            doc, rules, expect_verified=source.verified, release_obj=source.release
        )
        if require_verified and not is_verified:
            raise ValueError("需要已核验的野生动物发布档")
        if origin["kind"] == "illustrative" and not allow_demo:
            raise ValueError("已禁用演示模式，需要已核验的野生动物发布档")
        return ResolvedWildlife(
            profile=doc,
            source_kind=source.source_kind,
            verified=is_verified,
            release=source.release,
        )

    if isinstance(source, WildlifeRelease):
        doc = deepcopy(source.profile)
        _, is_verified = _verify_full_profile(
            doc, rules, expect_verified=source.verified, release_obj=source
        )
        if require_verified and not is_verified:
            raise ValueError("需要已核验的野生动物发布档")
        return ResolvedWildlife(
            profile=doc,
            source_kind="release",
            verified=is_verified,
            release=source,
        )

    if source is None or source is DEMO_FLAG or (isinstance(source, str) and source in DEMO_NAMES):
        if not allow_demo:
            raise ValueError("已禁用演示模式，需要已核验的野生动物发布档")
        return ResolvedWildlife(profile=load(BUNDLED), source_kind="illustrative", verified=False)

    if isinstance(source, dict):
        doc = deepcopy(source)
        origin, is_verified = _verify_full_profile(doc, rules)
        if require_verified and not is_verified:
            raise ValueError("需要已核验的野生动物发布档")
        if origin["kind"] == "illustrative" and not allow_demo:
            raise ValueError("已禁用演示模式，需要已核验的野生动物发布档")
        return ResolvedWildlife(
            profile=doc,
            source_kind="illustrative" if origin["kind"] == "illustrative" else ("release" if is_verified else "file"),
            verified=is_verified,
        )

    if isinstance(source, str):
        if not source.strip():
            raise ValueError("野生动物配置路径不能为空")
        if source in ("converted", "release_only"):
            if not isinstance(rules, Rules):
                raise ValueError("选择版本化转换野生动物必须提供 Rules")
            wdir = converted.wildlife_directory(root=root)
            if wdir is None:
                raise ValueError(f"未配置版本化野生动物发布目录；请设置 {converted.WILDLIFE_KEY} 或指定发布目录")
            rel = load_release(wdir, rules=rules, require_verified=True)
            return ResolvedWildlife(profile=deepcopy(rel.profile), source_kind="release", verified=rel.verified, release=rel)
        path = Path(source)
    elif isinstance(source, Path):
        if not str(source).strip():
            raise ValueError("野生动物配置路径不能为空")
        path = source
    else:
        raise ValueError("wildlife profile must be a path, release directory, dict, or mode name")

    if path.is_symlink():
        raise ValueError("野生动物配置路径不能是符号链接")
    if not path.exists():
        raise FileNotFoundError(f"找不到野生动物配置路径: {path}")

    is_release = path.is_dir() or path.name == MANIFEST or (path.is_file() and (path.parent / MANIFEST).exists())
    if is_release:
        if not isinstance(rules, Rules):
            raise ValueError("加载版本化野生动物发布目录必须提供 Rules")
        rel = load_release(path, rules=rules, require_verified=True)
        return ResolvedWildlife(profile=deepcopy(rel.profile), source_kind="release", verified=rel.verified, release=rel)

    doc = load(path)
    origin, is_verified = _verify_full_profile(doc, rules)
    if origin["kind"] == "illustrative":
        if not allow_demo:
            raise ValueError("已禁用演示模式，需要已核验的野生动物发布档")
        return ResolvedWildlife(profile=doc, source_kind="illustrative", verified=False)
    if require_verified and not is_verified:
        raise ValueError("缺少版本化发布清单 release.json 与已核验固定摘要，不能作为已核验转换档加载")
    return ResolvedWildlife(profile=doc, source_kind="file", verified=is_verified)


# ----- opening books ------------------------------------------------------------------
def load(source=None):
    """A complete profile document: the bundled demonstration, a path or a dict."""
    if isinstance(source, ResolvedWildlife):
        return deepcopy(source.profile)
    if isinstance(source, WildlifeRelease):
        return deepcopy(source.profile)
    if isinstance(source, dict):
        return deepcopy(source)
    if source is None or source is DEMO_FLAG:
        path = BUNDLED
    else:
        if isinstance(source, str) and not source.strip():
            raise ValueError("野生动物配置路径不能为空")
        path = Path(source)
        if not str(path).strip():
            raise ValueError("野生动物配置路径不能为空")
    return _strict_loads(path.read_text(encoding="utf8"), "wildlife profile")


def _derive_opening_core(book, profile, *, rules=None, attach_release=None, check_pin=True):
    """Deterministic core derivation from ``(base_book, full_profile)``."""
    from .harvest import default_config

    if not isinstance(book, dict):
        raise ValueError("opening book must be an object")
    _keys(profile, _PROFILE_KEYS, "wildlife profile")
    systems = book.get("systems") or {}
    if "harvest" not in systems:
        raise ValueError("wildlife needs an opening with the harvest system")
    if "wildlife" in systems or "wildlife" in book:
        raise ValueError("this opening already has wildlife")
    base_opening_sha = digest(book)
    new = deepcopy(book)
    systems = new["systems"]
    herd = systems.pop("livestock", None) or {}
    config = deepcopy({k: v for k, v in profile.items() if k not in ("sources", "replaces", "groups")})
    if attach_release is not None:
        config["provenance"]["release"] = deepcopy(attach_release)
    if rules is not None and check_pin:
        verify_rules(config.get("provenance"), rules, base_config_digest=_base_config_digest(config))
    for row in config.get("species", {}).values():
        if isinstance(row, dict) and row.get("behavior") == "herd":
            # A converted opening already knows these two. Never replace a value that is given.
            for key in ("speed", "capture_radius"):
                if key in row and row[key] is None and key in herd:
                    row[key] = herd[key]
    species, _ = parse(config)

    harvest = systems["harvest"] = dict(systems["harvest"] or {})
    if "sources" not in harvest:
        harvest.update({**default_config(), **harvest})
    sources = harvest["sources"] = dict(harvest["sources"])
    like = _keys(profile.get("sources", {}), species, "sources")
    derived_sources = []
    for sp in species.values():
        if sp.name != sp.kind or sp.behavior == "predator" or sp.kind in sources:
            continue
        base = like.get(sp.kind)
        if base not in sources:
            raise UnknownParameter(f"野生动物 {sp.kind} 的采集参数未知：开局没有来源 {base!r}")
        sources[sp.kind] = deepcopy(sources[base])
        if sp.behavior in HUNTED:
            # The kill is played out with hit points. Do not charge for it a second time.
            sources[sp.kind]["prep_seconds"] = 0
        derived_sources.append(sp.kind)

    replaced = profile.get("replaces", [])
    if not isinstance(replaced, list) or not all(isinstance(s, str) for s in replaced):
        raise ValueError("replaces must list harvest sources")
    if named := new.get("site_sources"):
        if not isinstance(named, list) or len(named) != len(new.get("sites", [])):
            raise ValueError("site_sources must match sites")
        keep = [i for i, source in enumerate(named) if source not in replaced]
        for key in _SITE_ARRAY_KEYS:
            if key in new:
                if not isinstance(new[key], list) or len(new[key]) != len(named):
                    raise ValueError(f"{key} must match sites")
                new[key] = [new[key][i] for i in keep]
    systems["wildlife"] = config
    new["wildlife"] = {"groups": deepcopy(profile.get("groups", []))}
    _groups(new["wildlife"], species)

    ob_core = None
    derived_sha = None
    rel = config["provenance"].get("release")
    if isinstance(rel, dict):
        ob_core = dict(
            schema=OPENING_SCHEMA,
            rule=OPENING_RULE,
            base_opening_sha256=base_opening_sha,
            wildlife_sha256=rel["wildlife_sha256"],
            groups_sha256=digest(new["wildlife"]["groups"]),
            sources_sha256=digest(like),
            replaces_sha256=digest(replaced),
            sources=deepcopy(like),
            replaces=deepcopy(replaced),
            derived_sources=sorted(derived_sources),
            harvest_sha256=digest(systems["harvest"]),
            sites_sha256=_opening_sites_digest(new),
        )
        derived_sha = _derived_opening_digest(new, ob_core)
    return new, ob_core, derived_sha


def _pinned_derived_opening_digest(opening_book, release_obj: WildlifeRelease, *, rules) -> str:
    """Compute the exact pinned ``derived_opening_sha256`` for ``(opening_book, release_obj)``."""
    rel_binding = _build_release_binding(release_obj)
    _, _, derived_sha = _derive_opening_core(
        opening_book,
        release_obj.profile,
        rules=rules,
        attach_release=rel_binding,
        check_pin=False,
    )
    return derived_sha


def opening(book, profile=None, *, rules=None, require_verified=False, require_opening_verified=False):
    """A new opening with separate animals in place of the generic animal sites.

    ``book`` is not modified. The result has its own digest, so no result, archive or
    frozen opening can be mistaken for it. When derived from a verified versioned release,
    ``provenance.opening.verified`` is ``True`` only when ``book`` and its deterministic
    derivation match the independently pinned ``opening_sha256`` and
    ``derived_opening_sha256``; different legitimate base openings remain usable with
    ``provenance.opening.verified=False`` (separating release verification from opening
    verification). Passing ``require_verified=True``, ``require_opening_verified=True``,
    or ``profile="converted"`` requires full verification and rejects partial certification.
    """
    from . import converted

    if not isinstance(book, dict):
        raise ValueError("opening book must be an object")
    strict_full = bool(require_verified or require_opening_verified)
    want_converted = profile == "converted"
    want_release_only = profile == "release_only"
    if want_release_only and strict_full:
        raise ValueError("需要完整已核验的野生动物开局，拒绝部分认证的 release_only 模式 (开局未核验)")
    must_verify_release = strict_full or want_converted or want_release_only
    resolved = resolve(
        profile,
        rules=rules,
        require_verified=must_verify_release,
        allow_demo=not must_verify_release,
    )
    new, ob_core, derived_sha = _derive_opening_core(book, resolved.profile, rules=rules, check_pin=True)
    if resolved.verified:
        pin = converted.wildlife_pin(rules.fingerprint)
        is_pinned_opening = bool(
            pin is not None
            and pin.opening_sha256 is not None
            and pin.derived_opening_sha256 is not None
            and ob_core["base_opening_sha256"] == pin.opening_sha256
            and derived_sha == pin.derived_opening_sha256
        )
        new["systems"]["wildlife"]["provenance"]["opening"] = dict(
            **ob_core,
            verified=is_pinned_opening,
            derived_opening_sha256=derived_sha,
        )
        verify_opening(
            new,
            rules,
            base_opening=book,
            require_opening_verified=(strict_full or want_converted),
        )
        if want_release_only and is_pinned_opening:
            raise ValueError("当前发布档已与当前开局完整核验，请使用 'converted' 模式而非 'release_only' 模式")
    elif must_verify_release:
        raise ValueError("当前野生动物开局未经完整核验 (开局未核验)")
    return new


def _lattice_capacity(spread):
    r = floor(spread)
    return sum(1 for y in range(-r, r + 1) for x in range(-r, r + 1) if hypot(x, y) <= spread)


def _positive_fraction(val, label):
    if val is None:
        raise UnknownParameter(f"野生动物组参数未知：{label}")
    num = number(val)
    if num <= 0:
        raise ValueError(f"{label} must be positive")
    return Fraction(val) if type(val) is int else Fraction(str(val))


def _parse_weights(raw, names, index):
    if raw is None:
        raise UnknownParameter(f"野生动物组参数未知：groups[{index}].weights")
    pairs = []
    if isinstance(raw, list):
        if len(raw) != len(names):
            raise ValueError(f"groups[{index}].weights length must match species length")
        for pos, (sp, w) in enumerate(zip(names, raw)):
            pairs.append((sp, _positive_fraction(w, f"groups[{index}].weights[{pos}]")))
    elif isinstance(raw, dict):
        if len(set(names)) != len(names):
            raise ValueError(f"groups[{index}].weights dict cannot be used with duplicate species entries")
        if set(raw) != set(names):
            raise ValueError(f"groups[{index}].weights keys must match group species")
        for sp in names:
            pairs.append((sp, _positive_fraction(raw[sp], f"groups[{index}].weights.{sp}")))
    else:
        raise ValueError(f"groups[{index}].weights must be a list or mapping")

    # Aggregate duplicate species in first-appearance order without deduplicating to uniform.
    totals = {}
    for sp, weight in pairs:
        totals[sp] = totals.get(sp, Fraction(0)) + weight
    total = sum(totals.values(), Fraction(0))
    return tuple((sp, weight / total) for sp, weight in totals.items())


def _parse_seats(raw, index):
    if raw is None:
        raise UnknownParameter(f"野生动物组参数未知：groups[{index}].seats")
    if not isinstance(raw, list) or len(raw) != 2:
        raise ValueError(f"groups[{index}].seats must be [min_seats, max_seats]")
    if any(v is None for v in raw):
        raise UnknownParameter(f"野生动物组参数未知：groups[{index}].seats")
    lo, hi = integer(raw[0], 1), integer(raw[1], 1)
    if lo > hi:
        raise ValueError(f"groups[{index}].seats min must not exceed max")
    return lo, hi


def _parse_map_size(raw, index):
    if raw is None:
        raise UnknownParameter(f"野生动物组参数未知：groups[{index}].map_size")
    cfg = _keys(raw, _MAP_SIZE_KEYS, f"groups[{index}].map_size")
    if not cfg:
        raise ValueError(f"groups[{index}].map_size must specify at least one bound")
    parsed = {}
    for key, val in cfg.items():
        if val is None:
            raise UnknownParameter(f"野生动物组参数未知：groups[{index}].map_size.{key}")
        parsed[key] = integer(val, 1)
    for lo_key, hi_key in (("min_width", "max_width"), ("min_height", "max_height"), ("min_area", "max_area")):
        if lo_key in parsed and hi_key in parsed and parsed[lo_key] > parsed[hi_key]:
            raise ValueError(f"groups[{index}].map_size {lo_key} must not exceed {hi_key}")
    return parsed


def _parse_scale(raw, spread, has_repeats, index):
    if raw is None:
        raise UnknownParameter(f"野生动物组参数未知：groups[{index}].scale")
    cfg = _keys(raw, _SCALE_KEYS, f"groups[{index}].scale")
    target = cfg.get("target")
    if target is None:
        raise UnknownParameter(f"野生动物组参数未知：groups[{index}].scale.target")
    if target not in ("count", "repeats"):
        raise ValueError(f"groups[{index}].scale.target must be 'count' or 'repeats'")
    if target == "repeats" and has_repeats:
        raise ValueError(f"groups[{index}] cannot specify both repeats and scale.target='repeats'")
    has_seats = "by_seats" in cfg
    has_area = "by_area" in cfg
    if has_seats and cfg["by_seats"] is None:
        raise UnknownParameter(f"野生动物组参数未知：groups[{index}].scale.by_seats")
    if has_area and cfg["by_area"] is None:
        raise UnknownParameter(f"野生动物组参数未知：groups[{index}].scale.by_area")
    if has_seats and has_area:
        raise ValueError(f"groups[{index}].scale cannot combine by_seats and by_area (冲突的缩放规则)")
    if not has_seats and not has_area:
        raise ValueError(f"groups[{index}].scale requires explicit by_seats or by_area")
    capacity = _lattice_capacity(spread) if target == "count" else None
    if has_seats:
        table = cfg["by_seats"]
        if not isinstance(table, dict) or not table:
            raise ValueError(f"groups[{index}].scale.by_seats must be a non-empty mapping")
        by_seats = {}
        for k, v in table.items():
            if not isinstance(k, str) or not k.isascii() or not k.isdigit() or str(int(k)) != k or int(k) < 1:
                raise ValueError(f"groups[{index}].scale.by_seats keys must be positive seat count strings")
            if v is None:
                raise UnknownParameter(f"野生动物组参数未知：groups[{index}].scale.by_seats.{k}")
            val = integer(v, 1)
            if capacity is not None and val > capacity:
                raise ValueError(f"groups[{index}] scaled count {val} does not fit spread {spread}")
            by_seats[int(k)] = val
        return {"target": target, "by_seats": by_seats}
    bands_raw = cfg["by_area"]
    if not isinstance(bands_raw, list) or not bands_raw:
        raise ValueError(f"groups[{index}].scale.by_area must be a non-empty list")
    bands = []
    for b_idx, row in enumerate(bands_raw):
        item = _keys(row, _AREA_BAND_KEYS, f"groups[{index}].scale.by_area[{b_idx}]")
        for key in ("min_area", "max_area", "value"):
            if key not in item or item[key] is None:
                raise UnknownParameter(f"野生动物组参数未知：groups[{index}].scale.by_area[{b_idx}].{key}")
        lo = integer(item["min_area"], 1)
        hi = integer(item["max_area"], 1)
        if lo > hi:
            raise ValueError(f"groups[{index}].scale.by_area[{b_idx}] min_area exceeds max_area")
        val = integer(item["value"], 1)
        if capacity is not None and val > capacity:
            raise ValueError(f"groups[{index}] scaled count {val} does not fit spread {spread}")
        bands.append((lo, hi, val))
    bands.sort()
    for (_, prev_hi, _), (next_lo, _, _) in zip(bands, bands[1:]):
        if next_lo <= prev_hi:
            raise ValueError(f"groups[{index}].scale.by_area bands must not overlap")
    return {"target": target, "by_area": tuple(bands)}


def _parse_nonneg_optional(row, key, index):
    if key not in row:
        return None
    val = row[key]
    if val is None:
        raise UnknownParameter(f"野生动物组参数未知：groups[{index}].{key}")
    return number(val)


def _groups(section, species):
    rows = _keys(section, ("groups",), "opening wildlife").get("groups")
    if not isinstance(rows, list):
        raise ValueError("wildlife groups must be a list")
    result = []
    for index, row in enumerate(rows):
        _keys(row, _GROUP_KEYS, "wildlife group")
        names = row.get("species")
        names = [names] if isinstance(names, str) else names
        if not isinstance(names, list) or not names or any(not isinstance(n, str) or n not in species for n in names):
            raise ValueError(f"wildlife group with unknown species {names!r}")
        band = row.get("distance")
        if not isinstance(band, list) or len(band) != 2:
            raise ValueError("wildlife group needs a [nearest, farthest] distance")
        if any(v is None for v in band):
            raise UnknownParameter(f"野生动物组参数未知：groups[{index}].distance")
        near, far = (number(v) for v in band)
        if not 0 < near <= far:
            raise ValueError("wildlife group distances must increase")
        if "count" in row and row["count"] is None:
            raise UnknownParameter(f"野生动物组参数未知：groups[{index}].count")
        if "spread" in row and row["spread"] is None:
            raise UnknownParameter(f"野生动物组参数未知：groups[{index}].spread")
        count, spread = integer(row.get("count"), 1), number(row.get("spread", 2))
        if count > _lattice_capacity(spread):
            raise ValueError("wildlife group does not fit its spread")
        terrains = row.get("terrains")
        if "terrains" in row and terrains is None:
            raise UnknownParameter(f"野生动物组参数未知：groups[{index}].terrains")
        if terrains is not None and (not isinstance(terrains, list) or not terrains
                                     or not all(isinstance(t, str) and t for t in terrains)):
            raise ValueError("terrains must be a non-empty list")
        weights = _parse_weights(row["weights"], names, index) if "weights" in row else None
        repeats = None
        if "repeats" in row:
            if row["repeats"] is None:
                raise UnknownParameter(f"野生动物组参数未知：groups[{index}].repeats")
            repeats = integer(row["repeats"], 1)
        seats = _parse_seats(row["seats"], index) if "seats" in row else None
        map_size = _parse_map_size(row["map_size"], index) if "map_size" in row else None
        scale = _parse_scale(row["scale"], spread, repeats is not None, index) if "scale" in row else None
        min_sep = _parse_nonneg_optional(row, "min_group_separation", index)
        avoid_forest = _parse_nonneg_optional(row, "avoid_forest_zone", index)
        avoid_cliff = _parse_nonneg_optional(row, "avoid_cliff_zone", index)
        min_edge = _parse_nonneg_optional(row, "min_distance_to_map_edge", index)
        result.append(GroupSpec(
            names=tuple(names),
            count=count,
            near=near,
            far=far,
            spread=spread,
            terrains=tuple(terrains) if terrains is not None else None,
            weights=weights,
            repeats=repeats,
            seats=seats,
            map_size=map_size,
            scale=scale,
            min_group_separation=min_sep,
            avoid_forest_zone=avoid_forest,
            avoid_cliff_zone=avoid_cliff,
            min_distance_to_map_edge=min_edge,
        ))
    return result


def _weighted_pick(rng, weighted):
    """Deterministic draw from normalized ``((species, Fraction), ...)`` weights."""
    u = rng.random()
    acc = Fraction(0)
    for sp, share in weighted[:-1]:
        acc += share
        if u < float(acc):
            return sp
    return weighted[-1][0]


def _dilate(cells, radius):
    if not cells or radius <= 0:
        return frozenset()
    span = floor(radius)
    if span <= 0:
        return frozenset(cells)
    blocked = set()
    for fx, fy in cells:
        for dy in range(-span, span + 1):
            for dx in range(-span, span + 1):
                blocked.add((fx + dx, fy + dy))
    return frozenset(blocked)


def _matches_map_size(grid, bounds):
    if bounds is None:
        return True
    area = grid.width * grid.height
    if "min_width" in bounds and grid.width < bounds["min_width"]:
        return False
    if "max_width" in bounds and grid.width > bounds["max_width"]:
        return False
    if "min_height" in bounds and grid.height < bounds["min_height"]:
        return False
    if "max_height" in bounds and grid.height > bounds["max_height"]:
        return False
    if "min_area" in bounds and area < bounds["min_area"]:
        return False
    if "max_area" in bounds and area > bounds["max_area"]:
        return False
    return True


def _resolve_scale(spec, seats, area, index):
    count = spec.count
    repeats = spec.repeats if spec.repeats is not None else 1
    if spec.scale is None:
        return count, repeats
    target = spec.scale["target"]
    if "by_seats" in spec.scale:
        if seats not in spec.scale["by_seats"]:
            raise UnknownParameter(
                f"野生动物组缩放未提供 {seats} 席的明确值：groups[{index}].scale.by_seats"
            )
        val = spec.scale["by_seats"][seats]
    else:
        matched = [v for lo, hi, v in spec.scale["by_area"] if lo <= area <= hi]
        if not matched:
            raise UnknownParameter(
                f"野生动物组缩放未提供图幅面积 {area} 的明确值：groups[{index}].scale.by_area"
            )
        val = matched[0]
    if target == "count":
        count = val
    else:
        repeats = val
    return count, repeats


def _reachable(grid, start):
    """Land cells joined to a start cell by side steps, past everything placed so far."""
    seen, queue = {start}, deque((start,))
    while queue:
        x, y = queue.popleft()
        for dx, dy in CARDINAL:
            cell = x+dx, y+dy
            if cell not in seen and grid.open(*cell, "land"):
                seen.add(cell)
                queue.append(cell)
    return seen


def populate(w, cfg, homes, section, seed):
    """Place the opening's groups around every home, in each seat's own forward direction.

    All seats get the same offsets wherever the terrain allows it. Otherwise each seat gets
    its own angle at the same distance. A group that does not fit every seat is left out for
    all of them and is recorded. The draws do not touch the World's random streams.
    Omitting all optional W7 fields preserves the original RNG stream and coordinates exactly.
    """
    module = w.livestock
    if not isinstance(module, Wildlife):
        raise ValueError("opening wildlife requires the wildlife system")
    groups = _groups(section, module.species)
    if (
        module.release_verified
        or module.verified
        or (isinstance(module.provenance, dict) and "release" in module.provenance)
    ):
        verify_rules(
            module.provenance,
            w.rules,
            base_config_digest=module._base_config,
            groups_digest=digest(section["groups"]),
            require_opening=True,
        )
    taken = {(floor(u.x), floor(u.y)) for u in w.units.values()}
    taken |= {(floor(n.pos[0]), floor(n.pos[1])) for n in w.nodes.values() if n.amount}
    land = {}
    for k in sorted(homes):
        unit = next((u for u in w.units.values() if u.owner == k and module._exposed(w, u)), None)
        land[k] = _reachable(w.grid, (floor(unit.x), floor(unit.y))) if unit else set()
    # Half a tile from an integral home is a tile center. Mirrored homes give mirrored centers.
    half = {k: tuple(.5 if float(v).is_integer() else 0. for v in home) for k, home in homes.items()}

    # Lazily computed zone exclusions (only built when a group enables the constraint).
    forest_cells = w.grid.forest
    cliff_cells = None
    zone_cache = {}

    def avoid_zone(kind, radius):
        if not radius or radius <= 0:
            return frozenset()
        nonlocal cliff_cells
        span = floor(radius)
        key = (kind, span)
        if key not in zone_cache:
            if kind == "forest":
                zone_cache[key] = _dilate(forest_cells, span)
            else:
                if cliff_cells is None:
                    cliff_cells = frozenset(
                        (x, y)
                        for y, row in enumerate(w.grid.rows)
                        for x, ch in enumerate(row)
                        if ch == "#"
                    )
                zone_cache[key] = _dilate(cliff_cells, span)
        return zone_cache[key]

    # Track placed wildlife positions with each group's declared minimum separation.
    placed = [(n.pos, 0.0) for uid, n in w.nodes.items() if uid in module.animals and n.amount]
    placed += [(a.pos, 0.0) for a in module.predators.values()]
    has_any_sep = any((g.min_group_separation or 0) > 0 for g in groups)

    def cells(k, points, near, edge, forbidden_forest, forbidden_cliff, req_sep):
        (hx, hy), (ax, ay), side = homes[k], half[k], w.players[k].slot.facing
        out = []
        for dx, dy in points:
            pos = hx + side*(dx+ax), hy + dy+ay
            cell = floor(pos[0]), floor(pos[1])
            own = dist(pos, homes[k])
            if (not (edge <= pos[0] <= w.grid.width-edge and edge <= pos[1] <= w.grid.height-edge)
                    or cell not in land[k] or cell in taken or w.grid.rows[cell[1]][cell[0]] != "."
                    or cell in forbidden_forest or cell in forbidden_cliff
                    or own < near-1.5 or any(dist(pos, h) < own for i, h in homes.items() if i != k)):
                return None
            if has_any_sep:
                for q, other_sep in placed:
                    limit = req_sep if req_sep >= other_sep else other_sep
                    if limit > 0 and dist(pos, q) < limit - 1e-9:
                        return None
            out.append(pos)
        return out

    def separated_across_seats(found, req_sep):
        if req_sep <= 0:
            return True
        seat_rows = list(found.values())
        for i, row_a in enumerate(seat_rows):
            for row_b in seat_rows[i + 1:]:
                for pa in row_a:
                    for pb in row_b:
                        if dist(pa, pb) < req_sep - 1e-9:
                            return False
        return True

    seats_n = len(homes)
    area = w.grid.width * w.grid.height
    stem, local = f"{seed}:wildlife:{cfg.terrain}:{len(cfg.teams)}:{cfg.spacing}", {}
    for index, spec in enumerate(groups):
        if spec.terrains is not None and cfg.terrain not in spec.terrains:
            continue
        if spec.seats is not None and not (spec.seats[0] <= seats_n <= spec.seats[1]):
            continue
        if not _matches_map_size(w.grid, spec.map_size):
            continue
        count, repeats = _resolve_scale(spec, seats_n, area, index)
        edge = max(1.0, float(spec.min_distance_to_map_edge)) if spec.min_distance_to_map_edge is not None else 1.0
        req_sep = float(spec.min_group_separation) if spec.min_group_separation is not None else 0.0
        forb_forest = avoid_zone("forest", spec.avoid_forest_zone)
        forb_cliff = avoid_zone("cliff", spec.avoid_cliff_zone)
        use_repeat_suffix = repeats > 1 or spec.repeats is not None or spec.scale is not None

        for rep in range(repeats):
            rng = Random(f"{stem}:{index}:{rep}" if use_repeat_suffix and rep > 0 else f"{stem}:{index}")
            # One map has one kind of herd animal, one kind of boar and so on.
            if spec.weights is None:
                name = local.setdefault(spec.names, spec.names[int(rng.random()*len(spec.names))])
            else:
                pool_key = ("weighted", spec.weights)
                name = local.setdefault(pool_key, _weighted_pick(rng, spec.weights))
            r = floor(spec.spread)
            ring = [(x, y) for y in range(-r, r+1) for x in range(-r, r+1) if hypot(x, y) <= spec.spread]
            ring = sorted(ring, key=lambda _: rng.random())[:count]
            if len(ring) < count:
                raise ValueError("wildlife group does not fit its spread")

            def offsets(radius):
                angle = 2*pi*rng.random()
                cx, cy = floor(radius*cos(angle)), floor(radius*sin(angle))
                return [(cx+x, cy+y) for x, y in ring]

            def shared():
                for _ in range(ATTEMPTS):
                    points = offsets(spec.near + (spec.far-spec.near)*rng.random())
                    found = {k: cells(k, points, spec.near, edge, forb_forest, forb_cliff, req_sep) for k in homes}
                    if (all(found.values())
                            and len({p for row in found.values() for p in row}) == count*len(homes)
                            and separated_across_seats(found, req_sep)):
                        return found
                return None

            def separate():
                for _ in range(ATTEMPTS//10):
                    radius, found = spec.near + (spec.far-spec.near)*rng.random(), {}
                    for k in homes:
                        for _ in range(ATTEMPTS//10):
                            if row := cells(k, offsets(radius), spec.near, edge, forb_forest, forb_cliff, req_sep):
                                found[k] = row
                                break
                        else:
                            break
                    if (len(found) == len(homes)
                            and len({p for r in found.values() for p in r}) == count*len(homes)
                            and separated_across_seats(found, req_sep)):
                        return found
                return None

            found = shared() or separate()
            if found is None:
                tag = f"{name}:{index}#{rep}" if repeats > 1 else f"{name}:{index}"
                module.unplaced.append(tag)
                extra = {"repeat": rep} if repeats > 1 else {}
                w.event("wildlife_unplaced", 0, species=name, group=index, count=count, **extra)
                continue
            for row in zip(*(found[k] for k in homes)):
                for pos in row:
                    module.add(w, name, pos)
                    taken.add((floor(pos[0]), floor(pos[1])))
                    if has_any_sep:
                        placed.append((pos, req_sep))
