"""Turn on any set of native modules from one library, and report what each really did.

    with use_modules("/abs/libaoes_native.so", ("command", "combat")) as kit:
        world.step(intents)
        print(kit.report())

This only nests the separate opt-in contexts. Every module keeps its own switch, version and
fallback rules, and Python stays the default for the modules that are not named.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from platform import machine, python_version, system
import subprocess

from . import ABI_VERSION, use_native
from .ai import AI_VERSION, use_native_ai
from .combat import COMBAT_VERSION, use_combat
from .command import COMMAND_VERSION, use_commands
from .economy import ECONOMY_VERSION, use_economy
from .evidence import library
from .research import RESEARCH_VERSION, use_research

__all__ = ("MODULES", "Kit", "provenance", "use_modules")

# "core" is the original kernel set behind use_native: sight, straight lines, routes, movement.
MODULES = ("core", "command", "combat", "research", "economy", "ai")
VERSIONS = {"abi": ABI_VERSION, "command": COMMAND_VERSION, "combat": COMBAT_VERSION,
            "research": RESEARCH_VERSION, "economy": ECONOMY_VERSION, "ai": AI_VERSION}


class Kit:
    """The open module handles by name."""

    def __init__(self, handles):
        self.handles = handles

    def report(self):
        """One row per module: ``backend``, ``calls``, ``completed`` and ``fallback``.

        ``backend`` is what ran, not what was asked for: "rust" needs a call that entered the
        library. ``completed`` counts finished native work in the module's own units.
        ``fallback`` counts work left to Python.
        """
        return {name: _row(name, self.handles.get(name)) for name in MODULES}


def _row(name, api):
    if api is None:
        return dict(enabled=False, backend="python", calls={}, completed={}, fallback={})
    if name == "command":
        report = api.report()
        calls = report["calls"]
        completed = {verb: sum(rows.values()) for verb, rows in report["native"].items()}
        fallback = {f"{cause}/{verb}": sum(rows.values())
                    for cause, verbs in report["python"].items() for verb, rows in verbs.items()}
    elif name == "combat":
        calls, completed, fallback = api.calls, api.work, api.fallbacks
    elif name == "ai":
        report = api.report()
        calls, fallback = report["calls"], report["python"]
        completed = {k: v for k, v in report.items() if k.endswith("_native")}
    elif name == "core":
        stats = api.stats()
        calls, completed, fallback = (stats[key] for key in ("calls", "completed", "fallbacks"))
    else:
        calls, completed, fallback = api.calls, api.completed, api.fallbacks
    return dict(enabled=True, backend="rust" if any(calls.values()) else "python",
                calls=calls, completed=completed, fallback=fallback)


@contextmanager
def use_modules(path, modules=MODULES, *, combat_fallback=False, ai_minimum=8):
    """Open the named modules of one trusted local library for the length of the block.

    ``combat_fallback`` and ``ai_minimum`` are passed on to ``use_combat`` and ``use_native_ai``.
    """
    modules = tuple(modules)
    if len(set(modules)) != len(modules) or set(modules) - set(MODULES):
        raise ValueError(f"expected distinct names out of {MODULES}, got {modules}")
    openers = {"core": lambda: use_native(path), "command": lambda: use_commands(path),
               "combat": lambda: use_combat(path, fallback=combat_fallback),
               "research": lambda: _research(path), "economy": lambda: use_economy(path),
               "ai": lambda: use_native_ai(path, minimum=ai_minimum)}
    with _nested([(name, openers[name]) for name in MODULES if name in modules], {}) as handles:
        yield Kit(handles)


@contextmanager
def _nested(openers, handles):
    if not openers:
        yield handles
        return
    (name, opener), *rest = openers
    with opener() as handle, _nested(rest, {**handles, name: handle}) as opened:
        yield opened


def _research(path):
    # The research kernels take a loaded library. Loading it here must not turn "core" on.
    with use_native(path) as api:
        pass
    return use_research(api)


def _git(*args):
    root = Path(__file__).resolve().parents[2]
    try:
        return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                              text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def provenance(path):
    """Which library this is, and which checkout runs it, for a written report.

    ``library`` is the identity from ``evidence.library``. Its ``problems`` are empty only when
    the library reports the same Rust sources as this checkout. ``commit`` describes the
    checkout, so it names the library's sources only if ``problems`` is empty and ``dirty`` is
    false.
    """
    with use_native(path) as api:
        info = library(path, api)
    status = _git("status", "--porcelain", "--", "sim")
    return dict(library=info, library_bytes=Path(path).stat().st_size, versions=dict(VERSIONS),
                commit=_git("rev-parse", "HEAD"), tree=_git("rev-parse", "HEAD^{tree}"),
                native_tree=_git("rev-parse", "HEAD:sim/native"),
                dirty=None if status is None else bool(status),
                platform=f"{system()} {machine()}", python=python_version())
