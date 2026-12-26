"""Trusted local runtime configuration, scoped activation, and reporting for the six native modules.

No library discovery or environment lookup happens here. Callers pass an explicit local
absolute path (and optional preset/module configuration) from a trusted startup entrypoint.
Public reports and API payloads never include local filesystem paths.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Iterable

from . import _CURRENT as _CORE_VAR
from . import _validate_path, use_native
from .ai import _CURRENT as _AI_VAR
from .combat import _CURRENT as _COMBAT_VAR
from .command import _CURRENT as _COMMAND_VAR
from .economy import _CURRENT as _ECONOMY_VAR
from . import evidence
from .research import _CURRENT as _RESEARCH_VAR
from .unified import MODULES, VERSIONS, Kit, use_modules

__all__ = (
    "MODULE_LABELS",
    "MODULES",
    "NativeHost",
    "NativeScope",
    "Preset",
    "PYTHON_PRESET",
    "active_modules",
    "default_presets",
    "diff_reports",
    "inspect_library",
    "merge_reports",
    "parse_modules",
    "parse_preset",
    "parse_presets",
)

_VARS = {
    "core": _CORE_VAR,
    "command": _COMMAND_VAR,
    "combat": _COMBAT_VAR,
    "research": _RESEARCH_VAR,
    "economy": _ECONOMY_VAR,
    "ai": _AI_VAR,
}

MODULE_LABELS = {
    "core": "核心（视野/寻路/移动）",
    "command": "命令（校验/排序/回执）",
    "combat": "战斗（伤害/弹道/范围）",
    "research": "科技（文明/研究/升级）",
    "economy": "经济（账目/采集/建造/贸易）",
    "ai": "AI（PER/XS 扫描/内政查询）",
}

_UNUSED_REASONS = {
    "core": "已启用，但当前路径尚未触发视野/寻路/移动原生调用",
    "command": "已启用，但当前路径尚未提交或执行可原生化的命令批次",
    "combat": "已启用，但当前路径尚未发生战斗伤害或弹道结算",
    "research": "已启用，但当前路径尚未触发文明属性/研究准入/单位升级计算",
    "economy": "已启用，但当前路径尚未触发经济账目/采集/施工/贸易计算",
    "ai": "已启用，但当前路径尚未触发原生 AI 扫描或内政查询",
}

_PRESET_ID = re.compile(r"^[a-z0-9][a-z0-9_+-]{0,31}$")
_TOKEN_SPLIT = re.compile(r"[,+]")


@dataclass(frozen=True, slots=True)
class Preset:
    """One administrator-approved backend combination."""

    id: str
    label: str
    modules: tuple[str, ...]

    def public(self) -> dict:
        return dict(id=self.id, label=self.label, modules=list(self.modules))


PYTHON_PRESET = Preset("python", "纯 Python（默认）", ())


def active_modules() -> tuple[str, ...]:
    """Modules currently bound in this thread/task ContextVar scope."""
    return tuple(name for name in MODULES if _VARS[name].get() is not None)


def parse_modules(spec) -> tuple[str, ...]:
    """Parse and validate a non-empty distinct subset of MODULES.

    Accepts ``"all"``, a comma/plus-separated string (e.g. ``"core,combat"``),
    or an iterable of distinct module names. Returns names in canonical MODULES order.
    """
    if isinstance(spec, str):
        raw = spec.strip()
        if not raw:
            raise ValueError(f"native module list must not be empty; choose 'all' or names from {MODULES}")
        if raw == "all":
            return MODULES
        parts = [part.strip() for part in _TOKEN_SPLIT.split(raw)]
        if any(not part for part in parts):
            raise ValueError(f"invalid native module specification {spec!r}")
    elif isinstance(spec, Iterable) and not isinstance(spec, (bytes, bytearray, dict)):
        parts = []
        for item in spec:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"native module names must be non-empty strings, got {item!r}")
            parts.append(item.strip())
        if not parts:
            raise ValueError(f"native module list must not be empty; choose 'all' or names from {MODULES}")
        if parts == ["all"]:
            return MODULES
    else:
        raise TypeError("native modules must be a string or iterable of module names")
    if "all" in parts:
        raise ValueError("'all' cannot be combined with individual module names")
    unknown = sorted(set(parts) - set(MODULES))
    if unknown:
        raise ValueError(f"unknown native module(s): {', '.join(unknown)}; expected subset of {MODULES}")
    if len(set(parts)) != len(parts):
        raise ValueError(f"duplicate native module names in {spec!r}")
    chosen = set(parts)
    return tuple(name for name in MODULES if name in chosen)


def _preset_label(modules: tuple[str, ...]) -> str:
    if not modules:
        return PYTHON_PRESET.label
    if modules == MODULES:
        return "Rust · 全部六组"
    if len(modules) == 1:
        name = modules[0]
        return f"Rust · {name}（{MODULE_LABELS[name].split('（', 1)[0]}）"
    return "Rust · " + " + ".join(modules)


def parse_preset(spec: str) -> Preset:
    """Parse one administrator backend preset, e.g. ``all``, ``core,combat``, or ``fast=core,combat``."""
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("native preset specification must be a non-empty string")
    text = spec.strip()
    if text == "python":
        return PYTHON_PRESET
    if "=" in text:
        pid, mod_spec = text.split("=", 1)
        pid = pid.strip()
        if not pid or pid == "python" or not _PRESET_ID.fullmatch(pid):
            raise ValueError(f"invalid native preset id {pid!r}")
        modules = parse_modules(mod_spec)
        return Preset(pid, f"Rust · {pid}（{'+'.join(modules)}）", modules)
    modules = parse_modules(text)
    pid = "all" if modules == MODULES else "+".join(modules)
    return Preset(pid, _preset_label(modules), modules)


def default_presets() -> tuple[Preset, ...]:
    """Default admin preset menu when a trusted library is supplied without explicit --native-preset."""
    return (
        PYTHON_PRESET,
        *(Preset(name, _preset_label((name,)), (name,)) for name in MODULES),
        Preset("all", _preset_label(MODULES), MODULES),
    )


def parse_presets(specs: Iterable[str]) -> tuple[Preset, ...]:
    """Build a unique ordered tuple of presets starting with PYTHON_PRESET."""
    by_id = {PYTHON_PRESET.id: PYTHON_PRESET}
    for raw in specs:
        preset = parse_preset(raw)
        if preset.id in by_id:
            if by_id[preset.id].modules != preset.modules:
                raise ValueError(f"conflicting native preset id {preset.id!r}")
            continue
        by_id[preset.id] = preset
    return tuple(by_id.values())


def _source_status(info: dict) -> str:
    problems = info.get("problems") or ()
    if not problems:
        return "matched"
    joined = " ".join(problems).lower()
    if "cannot be read" in joined:
        return "missing"
    if "different rust sources" in joined or "does not report its build source" in joined or "rust sources are not available" in joined:
        return "mismatch"
    return "invalid"


def _public_library(info: dict | None, *, status: str | None = None, problems: list[str] | None = None) -> dict:
    """Sanitized library provenance for APIs, logs and replays. Never includes local file paths."""
    if info is None:
        return dict(
            sourceStatus=status or "unconfigured",
            abi=None,
            sha256=None,
            crate=None,
            profile=None,
            target=None,
            source=None,
            expectedSource=evidence.source_id(),
            compiler=None,
            versions=dict(VERSIONS),
            problems=list(problems or ()),
        )
    all_problems = list(problems if problems is not None else info.get("problems", ()))
    return dict(
        sourceStatus=status or _source_status(dict(info, problems=all_problems)),
        abi=info.get("abi"),
        sha256=info.get("sha256"),
        crate=info.get("crate"),
        profile=info.get("profile"),
        target=info.get("target"),
        source=info.get("source"),
        expectedSource=info.get("expected_source"),
        compiler=info.get("compiler"),
        versions=dict(VERSIONS),
        problems=all_problems,
    )


def inspect_library(path, modules: Iterable[str] = MODULES, *, require_source_match: bool = True) -> dict:
    """Validate a trusted local library path, its ABI/module symbols, and its source identity.

    Returns sanitized provenance (no path). Raises on invalid path, missing/unreadable file,
    incompatible ABI/module versions, or source mismatch when ``require_source_match`` is true.
    """
    path_str = _validate_path(path)
    chosen = parse_modules(modules)
    target = Path(path_str)
    if target.is_dir():
        raise ValueError("native library path must be a regular file, not a directory")
    with use_native(path_str) as api:
        info = evidence.library(path_str, api)
    # Verify every requested module loads cleanly with matching ABI/module versions.
    with use_modules(path_str, chosen):
        pass
    summary = _public_library(info)
    if require_source_match and summary["problems"]:
        raise ValueError(
            "Rust 动态库未通过源码版本校验，拒绝启用：" + "；".join(summary["problems"])
        )
    return summary


def _non_zero(mapping: dict) -> dict:
    return {k: v for k, v in sorted(mapping.items()) if v}


def _describe_module(name: str, row: dict, *, started: bool) -> dict:
    enabled = bool(row["enabled"])
    calls = {k: int(v) for k, v in sorted(row.get("calls", {}).items())}
    completed = {k: int(v) for k, v in sorted(row.get("completed", {}).items())}
    fallback = _non_zero({k: int(v) for k, v in row.get("fallback", {}).items()})
    calls_total = sum(calls.values())
    completed_total = sum(completed.values())
    fallback_total = sum(fallback.values())
    called = calls_total > 0
    backend = "rust" if called else "python"
    if not enabled:
        status = "disabled"
        reason = "未在当前后端组合中启用，使用 Python"
    elif called and fallback_total:
        status = "active_with_fallback"
        items = "、".join(f"{k}({v})" for k, v in list(fallback.items())[:6])
        reason = f"已调用 Rust，部分情况回退 Python：{items}"
    elif called:
        status = "active"
        reason = ""
    elif fallback_total:
        status = "enabled_unused"
        items = "、".join(f"{k}({v})" for k, v in list(fallback.items())[:6])
        reason = f"已启用但未进入 Rust，全部回退 Python：{items}"
    elif not started:
        status = "enabled_unused"
        reason = "已启用，对局尚未推进或尚未触发该模块"
    else:
        status = "enabled_unused"
        reason = _UNUSED_REASONS[name]
    return dict(
        enabled=enabled,
        called=called,
        backend=backend,
        status=status,
        label=MODULE_LABELS[name],
        calls=calls,
        completed=completed,
        fallback=fallback,
        callsTotal=calls_total,
        completedTotal=completed_total,
        fallbackTotal=fallback_total,
        reason=reason,
    )


def format_kit_report(raw: dict, *, started: bool = True) -> dict:
    """Enrich a ``Kit.report()`` dict with call flags, status codes, and Python fallback/unused reasons."""
    return {name: _describe_module(name, raw[name], started=started) for name in MODULES}


def diff_reports(before: dict, after: dict, *, started: bool = True) -> dict:
    """Difference between two raw ``Kit.report()`` snapshots, formatted with reasons."""
    delta = {}
    for name in MODULES:
        a, b = before[name], after[name]
        calls = {k: b["calls"].get(k, 0) - a["calls"].get(k, 0) for k in sorted({*a["calls"], *b["calls"]})}
        completed = {
            k: b["completed"].get(k, 0) - a["completed"].get(k, 0)
            for k in sorted({*a["completed"], *b["completed"]})
        }
        fallback = {
            k: b["fallback"].get(k, 0) - a["fallback"].get(k, 0)
            for k in sorted({*a["fallback"], *b["fallback"]})
            if b["fallback"].get(k, 0) - a["fallback"].get(k, 0) > 0
        }
        delta[name] = dict(
            enabled=b["enabled"],
            backend="rust" if any(calls.values()) else "python",
            calls=calls,
            completed=completed,
            fallback=fallback,
        )
    return format_kit_report(delta, started=started)


def merge_reports(reports: Iterable[dict], *, started: bool = True) -> dict:
    """Sum multiple formatted or raw per-module reports."""
    acc = {
        name: dict(enabled=False, backend="python", calls={}, completed={}, fallback={})
        for name in MODULES
    }
    for report in reports:
        for name in MODULES:
            src = report[name]
            dst = acc[name]
            dst["enabled"] = dst["enabled"] or bool(src["enabled"])
            for field in ("calls", "completed", "fallback"):
                for k, v in src.get(field, {}).items():
                    dst[field][k] = dst[field].get(k, 0) + int(v)
    return format_kit_report(acc, started=started)


class NativeScope:
    """An isolated, immutable backend binding for one simulation run, battle, or worker.

    ``activate()`` explicitly sets all six module ContextVars (enabled -> handle, disabled -> None)
    so outer contexts never leak in and threads/tasks never mix backends.
    """

    def __init__(
        self,
        preset: Preset,
        kit: Kit,
        library: dict,
        *,
        combat_fallback: bool = False,
        ai_minimum: int = 8,
    ):
        self.preset = preset
        self.kit = kit
        self.library = dict(library)
        self.combat_fallback = combat_fallback
        self.ai_minimum = ai_minimum

    @classmethod
    def python(cls, library: dict | None = None) -> NativeScope:
        return cls(PYTHON_PRESET, Kit({}), library or _public_library(None))

    @classmethod
    def open(
        cls,
        path,
        modules: Iterable[str] = MODULES,
        *,
        preset: Preset | None = None,
        require_source_match: bool = True,
        expected_sha256: str | None = None,
        expected_source: str | None = None,
        combat_fallback: bool = False,
        ai_minimum: int = 8,
    ) -> NativeScope:
        chosen = parse_modules(modules)
        path_str = _validate_path(path)
        target = Path(path_str)
        if target.is_dir():
            raise ValueError("native library path must be a regular file, not a directory")
        if expected_sha256 is not None:
            current_sha = evidence.file_sha256(path_str)
            if current_sha is None:
                raise ValueError("配置的 Rust 动态库已缺失或不可读，拒绝回退到 Python")
            if current_sha != expected_sha256:
                raise ValueError("配置的 Rust 动态库文件在启动后发生变化，请重启后再启用")
        if expected_source is not None and evidence.source_id() != expected_source:
            raise ValueError("本机 Rust 源码在启动后发生变化，请重新编译并重启")
        with use_native(path_str) as api:
            info = evidence.library(path_str, api)
        summary = _public_library(info)
        if require_source_match and summary["problems"]:
            raise ValueError(
                "Rust 动态库未通过源码版本校验，拒绝启用：" + "；".join(summary["problems"])
            )
        with use_modules(path_str, chosen, combat_fallback=combat_fallback, ai_minimum=ai_minimum) as kit:
            pass
        bound = preset or Preset(
            "all" if chosen == MODULES else "+".join(chosen),
            _preset_label(chosen),
            chosen,
        )
        return cls(bound, kit, summary, combat_fallback=combat_fallback, ai_minimum=ai_minimum)

    @property
    def modules(self) -> tuple[str, ...]:
        return self.preset.modules

    @contextmanager
    def activate(self):
        """Activate exactly this scope's enabled modules and force all others to None (Python)."""
        tokens = [(var, var.set(self.kit.handles.get(name))) for name, var in _VARS.items()]
        try:
            yield self
        finally:
            for var, token in reversed(tokens):
                var.reset(token)

    def raw_report(self) -> dict:
        raw = self.kit.report()
        return {
            name: dict(
                row,
                calls=dict(row.get("calls", {})),
                completed=dict(row.get("completed", {})),
                fallback=dict(row.get("fallback", {})),
            )
            for name, row in raw.items()
        }

    def meta(self) -> dict:
        """Static backend identity for battle/replay metadata. Contains no local file paths."""
        return dict(
            preset=self.preset.id,
            label=self.preset.label,
            requested=list(self.modules),
            enabled=list(self.modules),
            library=dict(self.library),
        )

    def seat_report(self) -> dict:
        """Seat-safe backend view for fog-of-war perspectives.

        Exposes only static startup configuration and verified library identity — never
        global runtime call/completion/fallback counts or command categories that vary
        with unseen opponent actions. Contains no local file paths.
        """
        return dict(
            preset=self.preset.id,
            label=self.preset.label,
            requested=list(self.modules),
            enabled=list(self.modules),
            library=dict(self.library),
            scope="seat",
            statsRedacted=True,
            redactionReason=(
                "坐席战争迷雾视角仅显示静态后端配置与库身份，不暴露全局调用、回退或命令类别统计；"
                "切换全图视角或查看离线回放可见完整合计。"
            ),
        )

    def report(self, *, started: bool = True) -> dict:
        """Full backend status and actual per-module execution counts. Contains no local paths."""
        rows = format_kit_report(self.kit.report(), started=started)
        called = [name for name in MODULES if rows[name]["called"]]
        return dict(
            preset=self.preset.id,
            label=self.preset.label,
            requested=list(self.modules),
            enabled=list(self.modules),
            called=called,
            activeBackend="rust" if called else "python",
            scope="referee",
            statsRedacted=False,
            library=dict(self.library),
            modules=rows,
        )


class NativeHost:
    """Administrator-configured local backend registry for Studio or multi-run hosts.

    Only presets explicitly approved at startup may be chosen by the UI or control channel.
    Arbitrary paths, downloads, or unapproved module combinations are always refused.
    """

    def __init__(
        self,
        *,
        path: str | None = None,
        presets: tuple[Preset, ...] = (PYTHON_PRESET,),
        default: str = "python",
        library: dict | None = None,
        available: bool = False,
        reason: str = "",
        require_source_match: bool = True,
    ):
        self._path = path
        self._presets = {p.id: p for p in presets}
        if PYTHON_PRESET.id not in self._presets:
            raise ValueError("python preset must always be available")
        if default not in self._presets:
            raise ValueError(f"default backend preset {default!r} is not in configured presets")
        self.default = default
        self.library = library or _public_library(None)
        self.available = available
        self.reason = reason
        self.require_source_match = require_source_match

    @classmethod
    def python_only(cls, *, reason: str = "启动时未配置可信 Rust 动态库，仅可使用 Python 后端",
                    library: dict | None = None) -> NativeHost:
        return cls(
            path=None,
            presets=(PYTHON_PRESET,),
            default="python",
            library=library or _public_library(None, status="unconfigured"),
            available=False,
            reason=reason,
        )

    @classmethod
    def configure(
        cls,
        path=None,
        *,
        modules=None,
        presets: Iterable[str] | None = None,
        require_source_match: bool = True,
    ) -> NativeHost:
        """Validate startup native configuration and return a locked NativeHost."""
        if path is None:
            if modules is not None or presets:
                raise ValueError("已指定 Rust 模块或预设，但未提供 --native-library 本地动态库路径")
            return cls.python_only()
        path_str = _validate_path(path)
        preset_specs = list(presets) if presets else []
        if preset_specs:
            allowed = parse_presets(preset_specs)
        elif modules is not None and not (isinstance(modules, str) and modules.strip() == "python"):
            chosen_default = parse_preset(modules if isinstance(modules, str) else ",".join(parse_modules(modules)))
            allowed = parse_presets([chosen_default.id])
            if chosen_default.id not in {p.id for p in allowed}:
                allowed = (*allowed, chosen_default)
        else:
            allowed = default_presets()
        default_id = "python"
        if modules is not None:
            target_modules = () if isinstance(modules, str) and modules.strip() == "python" else parse_modules(modules)
            if not target_modules:
                default_id = "python"
            else:
                match = next((p for p in allowed if p.modules == target_modules), None)
                if match is None:
                    if preset_specs:
                        raise ValueError("默认 --native-modules 不在已配置的 --native-preset 列表中")
                    extra = Preset("all" if target_modules == MODULES else "+".join(target_modules),
                                   _preset_label(target_modules), target_modules)
                    allowed = (*allowed, extra)
                    default_id = extra.id
                else:
                    default_id = match.id
        needed = tuple(name for name in MODULES if any(name in p.modules for p in allowed))
        if not needed:
            # Verify library even if only python preset was somehow requested with --native-library.
            needed = MODULES
        lib_info = inspect_library(path_str, needed, require_source_match=require_source_match)
        return cls(
            path=path_str,
            presets=allowed,
            default=default_id,
            library=lib_info,
            available=True,
            reason="",
            require_source_match=require_source_match,
        )

    @property
    def presets(self) -> tuple[Preset, ...]:
        return tuple(self._presets.values())

    def resolve(self, preset_id: str | None = None) -> Preset:
        chosen = self.default if preset_id is None else preset_id
        if not isinstance(chosen, str) or chosen not in self._presets:
            raise ValueError("后端组合未在启动时配置，拒绝切换或加载未授权后端")
        preset = self._presets[chosen]
        if preset.modules and (not self.available or self._path is None):
            raise ValueError(self.reason or "当前未配置可用的 Rust 动态库")
        return preset

    def check_integrity(self) -> dict:
        """Re-check whether a configured library still matches what was verified at startup."""
        if not self.available or self._path is None:
            return dict(self.library)
        expected_sha = self.library.get("sha256")
        expected_src = self.library.get("expectedSource")
        current_sha = evidence.file_sha256(self._path)
        current_src = evidence.source_id()
        problems = list(self.library.get("problems", ()))
        status = self.library.get("sourceStatus", "matched")
        if current_sha is None:
            status = "missing"
            problems = ["the library file is no longer readable on disk"]
        elif expected_sha and current_sha != expected_sha:
            status = "drifted"
            problems = ["the library file changed on disk after startup"]
        elif expected_src and current_src != expected_src:
            status = "mismatch"
            problems = ["the Rust sources changed after startup"]
        return dict(self.library, sourceStatus=status, problems=problems)

    def open_scope(self, preset_id: str | None = None) -> NativeScope:
        preset = self.resolve(preset_id)
        if not preset.modules:
            return NativeScope.python(self.check_integrity())
        status = self.check_integrity()
        if status["problems"]:
            raise ValueError(
                "配置的 Rust 动态库状态已变化，拒绝静默回退到 Python：" + "；".join(status["problems"])
            )
        try:
            return NativeScope.open(
                self._path,
                preset.modules,
                preset=preset,
                require_source_match=self.require_source_match,
                expected_sha256=self.library.get("sha256"),
                expected_source=self.library.get("expectedSource"),
            )
        except (OSError, ValueError, RuntimeError) as exc:
            text = str(exc)
            if self._path and self._path in text:
                raise ValueError("配置的 Rust 动态库加载或校验失败，拒绝启用；请在本机检查启动配置") from None
            raise

    def catalog_info(self, selected: str | None = None) -> dict:
        """Sanitized status and admin-approved preset list for /api/catalog and WS ready messages."""
        lib = self.check_integrity()
        usable = self.available and not lib["problems"]
        reason = self.reason
        if self.available and lib["problems"]:
            reason = "Rust 动态库状态异常，已禁用 Rust 选择：" + "；".join(lib["problems"])
        presets = [p.public() for p in self.presets] if usable else [PYTHON_PRESET.public()]
        current_id = selected if selected in {p["id"] for p in presets} else "python"
        return dict(
            available=usable,
            default=self.default if usable else "python",
            selected=current_id,
            reason=reason,
            library=lib,
            presets=presets,
            modules=[dict(kind=name, label=MODULE_LABELS[name]) for name in MODULES],
        )
