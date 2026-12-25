"""What a native run proves: which library ran, and which kernels finished in each scope.

A matching result alone does not show that Rust produced it. sim.native_check,
sim.native_join and sim.batch build their coverage reports from these helpers.
"""
from __future__ import annotations

from ctypes import CDLL
from hashlib import sha256
from pathlib import Path
import re

from . import ABI_VERSION, NativeAPI

KERNELS = ("visible", "straight", "route", "advance")
FALLBACKS = ("straight_short", "straight_outside", "route_outside")
COUNTERS = {"calls": KERNELS, "completed": KERNELS, "retries": ("route",),
            "failed": KERNELS, "fallbacks": FALLBACKS}
# The same files in the same order as SOURCES in src/lib.rs. Every file but src/ai/tests.rs.
SOURCES = ("Cargo.toml", "src/lib.rs", "src/ai.rs", "src/ai/govern.rs", "src/ai/program.rs",
           "src/ai/twister.rs", "src/ai/vm.rs", "src/ai/xs.rs", "src/combat.rs", "src/command.rs",
           "src/economy.rs", "src/motion.rs", "src/numeric.rs", "src/research.rs",
           "src/routing.rs", "src/sight.rs")


def zero():
    return {group: dict.fromkeys(names, 0) for group, names in COUNTERS.items()}


def measure(api):
    """Snapshot all counters. A stand-in without stats() never shows a completed call."""
    result = zero()
    read = getattr(api, "stats", None)
    for group, row in (read() if read else {"calls": api.calls}).items():
        result[group].update(row)
    return result


def since(api, before):
    now = measure(api)
    return {group: {k: n - before[group][k] for k, n in row.items()} for group, row in now.items()}


def add(total, part):
    for group, row in part.items():
        for k, n in row.items():
            total[group][k] += n


def uncovered(stats, required=KERNELS):
    return [k for k in KERNELS if k in required and not stats["completed"][k]]


def source_id():
    """The identity that a library built from the sources next to this file reports."""
    value = 0xcbf29ce484222325
    try:
        for name in SOURCES:
            text = Path(__file__).parent.joinpath(name).read_bytes()
            for byte in text.replace(b"\r", b"") + b"\xff":
                value = (value ^ byte) * 0x100000001b3 & 0xffffffffffffffff
    except OSError:
        return None
    return f"{value:016x}"


def file_sha256(path):
    try:
        return sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def library(path, api):
    """Identify a loaded library without recording its path. `problems` is empty if it is trusted."""
    problems = []
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raw = None
        problems.append("the library file cannot be read")
    real = type(api) is NativeAPI and isinstance(api._lib, CDLL)
    if not real:
        problems.append("the kernels are a stand-in, not a loaded dynamic library")
    text = api.build if real else None
    build = dict(part.split("=", 1) for part in (text or "").split() if "=" in part)
    expected = source_id()
    if real and not build.get("source"):
        problems.append("the library does not report its build source")
    elif real and expected is None:
        problems.append("the Rust sources are not available to compare")
    elif real and build["source"] != expected:
        problems.append("the library was built from different Rust sources")
    compiler = re.search(rb"rustc version ([ -~]+)", raw or b"")
    return dict(abi=ABI_VERSION if real else None, sha256=sha256(raw).hexdigest() if raw is not None else None,
                crate=build.get("crate"), profile=build.get("profile"), target=build.get("target"),
                source=build.get("source"), expected_source=expected,
                compiler=compiler[1].decode("ascii") if compiler else None, problems=problems)


def name(scope):
    where = scope["case"] if scope["case"] else "session"
    if scope["reverse"] is not None:
        where += " reversed" if scope["reverse"] else " forward"
    return f"{where}/{scope['phase']}"


def verdict(scopes, info, required=KERNELS):
    """Return (status, problems).

    pass: the library is identified and every scope finished every required kernel.
    partial: the same, but the caller asked for fewer than four kernels.
    incomplete: results agree, but something required was not proven to run.
    fail: a scope raised an error or diverged.
    """
    problems = [f"library: {text}" for text in info["problems"]]
    failed = False
    for scope in scopes:
        if scope["error"]:
            failed = True
            problems.append(f"{name(scope)}: {scope['error']}")
        for kernel, count in scope["failed"].items():
            if count:
                problems.append(f"{name(scope)}: {count} failed {kernel} call(s)")
        for kernel in scope["uncovered"]:
            # An open field needs no path search. Another case has to supply it.
            if kernel in scope["exempt"] and any(
                    other["phase"] == scope["phase"] and other["reverse"] == scope["reverse"]
                    and kernel in other["required"] and kernel not in other["uncovered"]
                    for other in scopes):
                continue
            problems.append(f"{name(scope)}: {kernel} never completed in the library")
    if failed:
        return "fail", problems
    if problems:
        return "incomplete", problems
    return ("pass" if set(required) == set(KERNELS) else "partial"), problems
