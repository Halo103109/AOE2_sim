"""PUBLIC STAND-IN for the joint conversion. Never evidence that Build 188329 works.

The files bundled with this repository are arranged as a live-v1 folder, and the
pinned digests are replaced inside the test process only. sim.studio itself has no
such switch: an unmodified launcher refuses this folder. All other checks still run.

Launch with ``python -B -m sim.tests.studio_standin --profiles DIR ...``.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
from unittest.mock import patch

from sim import converted
from sim.rules import Rules, digest

SIM = Path(__file__).resolve().parents[1]
TITLE = "公开替身 · 非 Build 188329"
NOTICE = "PUBLIC STAND-IN DATA. Build 188329 is not verified."

RULES = Rules.load(SIM / "standard.json")
BOOK = json.loads((SIM / "combined.json").read_text(encoding="utf8"))
SYSTEMS = json.loads((SIM / "examples" / "crossfire.json").read_text(encoding="utf8"))["systems"]
INDEX = dict(schema="sim.catalog.index.v1", rules_sha256=RULES.fingerprint,
             units={}, research={}, types={}, techs={}, lines={})
FILES = {"rules.json": SIM / "standard.json", "openings.json": BOOK, "systems.json": SYSTEMS,
         "lookup.json": INDEX}


def write(parent):
    """Create DIR/live-v1 and return its path."""
    base = Path(parent) / "live-v1"
    base.mkdir(parents=True)
    for name, data in FILES.items():
        raw = data.read_text(encoding="utf8") if isinstance(data, Path) else json.dumps(data)
        (base / name).write_text(raw, encoding="utf8")
    return base


@contextmanager
def pinned():
    """Pin the public digests. CIVS stays real, so any civilizations.json is still refused."""
    with (patch.multiple(converted, LIVE=RULES.fingerprint, BOOK=digest(BOOK),
                         WEAPONS=digest(SYSTEMS), INDEX=digest(INDEX)),
          patch.dict(converted.TITLES, {RULES.fingerprint: TITLE})):
        yield


def profiles():
    """In-process pairs. Use them only inside pinned()."""
    return {mode: converted.Converted(RULES, options, Path("stand-in"), Path("stand-in"))
            for mode, options in (("match", BOOK), ("arena", SYSTEMS))}


if __name__ == "__main__":
    import sys

    print(NOTICE, file=sys.stderr, flush=True)
    with pinned():
        # Import after pinning: battle and server copy these digests at import time.
        from sim.studio.__main__ import main
        main()
