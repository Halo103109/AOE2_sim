"""File destinations for CLI runs. Importing the engine never creates files."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import sys
from uuid import uuid4

KEY = "AOE2_DATA_DIR"


def setting(root, key):
    """Read one path setting only. No interpolation, expansion, or shell commands."""
    if key in os.environ:
        return os.environ[key]
    file = root / ".env"
    if not file.is_file():
        return None
    with file.open(encoding="utf-8-sig") as f:
        for line in f:
            name, sep, value = line.partition("=")
            if sep and name.strip() == key:
                value = value.strip()
                if value[:1] in ('"', "'"):
                    if len(value) < 2 or value[-1] != value[0]:
                        raise ValueError(f"unclosed path for {key}")
                    return value[1:-1]
                return value
    return None


def options(parser, *, viewer=False):
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--output", type=Path, help="save to this new file")
    target.add_argument("--data-dir", type=Path, help="base directory for automatically named results")
    if not viewer:
        target.add_argument("--stdout-only", action="store_true", help="do not save a file")


def base_directory(data_dir=None):
    root = Path.cwd()
    value = data_dir if data_dir is not None else setting(root, KEY)
    if value is not None and not str(value).strip():
        raise ValueError(f"empty {KEY}")
    return root / (value or "data")


def destination(args, kind, suffix=".json"):
    if args.output is not None:
        return args.output
    if getattr(args, "stdout_only", False):
        return None
    base = base_directory(args.data_dir)
    name = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}-{uuid4().hex[:10]}{suffix}"
    return base / "simulations" / kind / name


def saved(args, path):
    if args.output is None:
        print(f"saved: {path}", file=sys.stderr)


def emit(args, kind, text):
    path = destination(args, kind)
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text + "\n")
        saved(args, path)
    if args.output is None:
        print(text)
