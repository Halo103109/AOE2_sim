"""One extra Studio process for test_studio_imports, stopped at exact points by the test.

Uses the public stand-in data and self-written scripts only. The compatibility check is
replaced, because these cases are about files. Lines on stdin and stdout are the barriers.

    python -B -m sim.tests.studio_imports_worker BASE ACTION [--pause POINT] [--die POINT]

ACTION is JSON: {"body": hex, "label": ..., "replace": key} or {"remove": key}.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from sim import converted
from sim.studio import imports
from sim.tests import studio_standin as standin

# After the consistency check, after the package file, before and after the registry swap.
POINTS = {"checked": ("_unchanged", True), "stored": ("_store", True),
          "unsaved": ("_save", False), "saved": ("_save", True)}


def say(text):
    print(text, flush=True)


def wait():
    if not sys.stdin.readline():
        os._exit(3)  # The test is gone.


def stop(point, action):
    """Run action at one point inside the library."""
    name, after = POINTS[point]
    real = getattr(imports.Library, name)

    def method(self, *args):
        if not after:
            action()
        result = real(self, *args)
        if after:
            action()
        return result
    return patch.object(imports.Library, name, method)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    parser.add_argument("action", type=json.loads)
    parser.add_argument("--pause", choices=POINTS)
    parser.add_argument("--die", choices=POINTS)
    ns = parser.parse_args()
    real, told = imports._flock, []

    def flock(fd):
        try:
            real(fd)
        except OSError:
            if not told:
                told.append(say("waiting"))
            raise

    def pause():
        say("paused")
        wait()

    patches = [standin.pinned(), patch.object(imports, "_flock", flock),
               patch.object(imports, "preflight", return_value=dict(status="ok", levels=[], gaps=[], missing=[]))]
    if ns.pause:
        patches.append(stop(ns.pause, pause))
    if ns.die:
        patches.append(stop(ns.die, lambda: os._exit(9)))
    for item in patches:
        item.__enter__()
    library = imports.Library(ns.base, converted.load("match", ns.base))
    act = ns.action
    if "body" in act:
        chosen = library.select(bytes.fromhex(act["body"]))
        roots = chosen["roots"][chosen["entry"]]
        report = library.check(dict(
            token=chosen["token"], entry=chosen["entry"], per_root=roots["per_root"], xs_root=roots["xs_root"],
            civ="", require_civ=False, approximate=False, gather=False))
    say("ready")
    wait()
    try:
        if "remove" in act:
            library.remove(act["remove"])
            say("ok")
        else:
            say("ok " + library.commit(dict(token=chosen["token"], check=report["id"], label=act["label"],
                                            version="", replace=act.get("replace"))))
    except (ValueError, OSError) as exc:
        say("refused " + str(exc))


if __name__ == "__main__":
    main()
