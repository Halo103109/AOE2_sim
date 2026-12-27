"""Local map inventory, conversion, inspection and reproducible diagnostic runs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .. import converted
from ..output import base_directory, setting
from .binary import MAX_BINARY
from .library import Library, scan


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data-dir", type=Path)
    cli.add_argument("--profiles", type=Path)
    sources = cli.add_mutually_exclusive_group()
    sources.add_argument("--ai-config", type=Path)
    sources.add_argument("--builtin-only", action="store_true", help="do not read installed AI packages")
    cmd = cli.add_subparsers(dest="command", required=True)
    cmd.add_parser("scan", help="list supported file names without reading map contents").add_argument(
        "directory", type=Path)
    cmd.add_parser("list")
    for name in ("inspect", "preview", "metrics"):
        item = cmd.add_parser(name)
        item.add_argument("identity", help="full content id")
        if name == "metrics":
            item.add_argument("--reference", help="another imported map id")
    for name in ("import", "sweep", "compare", "compare-editor"):
        item = cmd.add_parser(name)
        item.add_argument("file", type=Path)
        item.add_argument("--editor-order", action="store_true",
                          help="RMS only. Register by owner, with terrain trees after scripted objects (experimental)")
        if name == "compare":
            positions = item.add_mutually_exclusive_group()
            positions.add_argument("--team-positions", dest="team_positions", action="store_true",
                                   help="override each recording and enable fixed team positions")
            positions.add_argument("--no-team-positions", dest="team_positions", action="store_false",
                                   help="override each recording and disable fixed team positions")
            item.set_defaults(team_positions=None)
        else:
            item.add_argument("--no-team-positions", action="store_true",
                              help="RMS only. Turn off fixed team positions without changing alliances")
        item.add_argument("--dependency", action="append", default=[], metavar="NAME=FILE",
                          help="explicit local RMS dependency, repeat for each include")
        if name in ("compare", "compare-editor"):
            item.add_argument("--html", type=Path, metavar="NEW_FILE.html",
                              help="write a new private, offline comparison of projected layouts")
        if name == "import":
            item.add_argument("--amounts-from", metavar="RECORD_ID",
                              help="pair scenario supplies with an imported recording after an exact location check")
            item.add_argument("--base-terrain", action="store_true",
                              help="editor scenarios only: opt in to DE base passability for known moddable terrain IDs")
            item.add_argument("--teams", help="RMS team per seat, e.g. 1,1,2,2 (0 for independent)")
            for field in ("seed", "players", "size"):
                item.add_argument("--"+field, type=int)
        elif name == "compare-editor":
            item.add_argument("--scene", required=True, nargs=2, action="append", metavar=("SEED", "FILE"),
                              help="declared map seed and DE scenario, one pair per export (up to 32)")
        elif name == "compare":
            item.add_argument("recordings", type=Path, nargs="+",
                              help="local DE openings, one or more, with the same RMS and dependencies")
        else:
            item.add_argument("--seeds", default="1,7,771")
            item.add_argument("--players", default="2,4")
            item.add_argument("--sizes", default="120,168")
            item.add_argument("--reference")
    for name in ("play", "resume"):
        item = cmd.add_parser(name)
        item.add_argument("--ticks", type=int, default=240, help="additional simulation ticks, 2 per second")
        item.add_argument("--checkpoint", type=int, help="capture an extra absolute tick")
        item.add_argument("--save", action="store_true", help="write a Studio replay and paired points")
        item.add_argument("--ack-diagnostic", action="store_true", help="acknowledge uncalibrated research only")
        if name == "play":
            item.add_argument("identity")
            item.add_argument("--ai", help="one registered key per seat, comma separated")
            item.add_argument("--strategy", help="one built-in strategy per seat, comma separated")
            item.add_argument("--wood-scout", help="opt-in built-in seats before swap, e.g. 2 or 1,3")
            item.add_argument("--food-scout", help="开局缺食侦察，仅限内置 AI，换边前的席号，例 2 或 1,3")
            item.add_argument("--civs", help="specify any unresolved civilizations, comma separated")
            item.add_argument("--swap", nargs="?", const="1,2", help="exchange controls only, default 1,2")
            item.add_argument("--reverse", action="store_true", help="mirror the physical map")
            item.add_argument("--seed", type=int, default=771, help="simulation seed, never regenerates the map")
            item.add_argument("--limit-s", type=int, default=3000)
        else:
            item.add_argument("replay", help="saved .json.gz name")
            item.add_argument("--from-tick", type=int, required=True)
    return cli


def read_file(path, limit):
    if not path.is_file():
        raise ValueError(f"未找到文件 {path.name}")
    with path.open("rb") as stream:
        data = stream.read(limit+1)
    if len(data) > limit:
        raise ValueError(f"所选文件过大 · {path.name}")
    return data


def dependencies(specs):
    items = {}
    budget = 2*1024**2
    for value in specs:
        label, sep, path = value.partition("=")
        if not sep or not label or not path or label in items or len(items) >= 64:
            raise ValueError("请逐个指定 --dependency 逻辑名称=本机路径，不可重复")
        items[label] = read_file(Path(path), budget)
        budget -= len(items[label])
    return items


def dispatch(args):
    op = args.command
    if op == "scan":
        return [dict(file=str(p), bytes=p.stat().st_size) for p in scan(args.directory)]
    profile = converted.load("match", args.profiles)
    maps = Library(profile, args.data_dir)
    if op == "list":
        return maps.listing()
    if op in ("inspect", "preview"):
        return maps.describe(args.identity, detail=op == "preview")
    if op == "metrics":
        from .metrics import measure
        return measure(maps.get(args.identity), maps.get(args.reference) if args.reference else None,
                       profile=profile)
    if op in ("import", "sweep", "compare", "compare-editor"):
        data = read_file(args.file, MAX_BINARY)
        deps = dependencies(args.dependency)
        report = None
        if op in ("compare", "compare-editor") and args.html is not None:
            from .visual import ComparisonPage
            report = ComparisonPage(args.html)
        if op == "compare-editor":
            from .metrics import compare_scenarios
            if (args.file.suffix.lower() != ".rms" or len(args.scene) > 32
                    or any(Path(path).suffix.lower() != ".aoe2scenario" for _, path in args.scene)):
                raise ValueError("请先指定一个 .rms 文件，再指定 1 至 32 组 --scene 种子 场景.aoe2scenario")
            refs = []
            for seed, path in args.scene:
                try:
                    declared = int(seed, 10)
                except ValueError:
                    declared = None
                refs.append((Path(path).name, Path(path), declared))
            compare = compare_scenarios
        elif op == "compare":
            from .metrics import compare_recordings
            if (args.file.suffix.lower() != ".rms" or len(args.recordings) > 32
                    or any(p.suffix.lower() != ".aoe2record" for p in args.recordings)):
                raise ValueError("请先指定一个 .rms 文件，再指定 1 至 32 个 .aoe2record 文件")
            refs = ((p.name, p) for p in args.recordings)
            compare = compare_recordings
        if op in ("compare", "compare-editor"):
            result = compare(profile, args.file.name, data, deps, refs,
                             read=lambda path: read_file(path, MAX_BINARY),
                             capture=report.capture if report else None, editor_order=args.editor_order,
                             team_positions=args.team_positions if op == "compare" else not args.no_team_positions)
            if report:
                report.write(result)
            return result
        if op == "sweep":
            from .metrics import sweep
            return sweep(maps, args, data, deps)
        options = {k: getattr(args, k) for k in ("seed", "size", "players", "teams")
                   if getattr(args, k) is not None}
        if args.no_team_positions:
            options["team_positions"] = False
        if args.editor_order:
            options["editor_order"] = True
        if deps:
            options["dependencies"] = deps
        return maps.add(args.file.name, data, base_terrain=args.base_terrain,
                        amounts_from=args.amounts_from, **options)
    from .diagnostics import run
    if args.builtin_only:
        return run(maps, {}, args)
    from ..studio.imports import Library as ScriptLibrary
    from ..studio.packages import registry
    conf = args.ai_config or setting(Path.cwd(), "AOE2_STUDIO_AI")
    manual = registry(conf, *converted.script_catalog(profile)) if conf else {}
    installed = ScriptLibrary(base_directory(args.data_dir), profile, manual)
    if installed.error:
        raise ValueError(installed.error)
    return run(maps, installed.scripts(), args)


def main():
    cli = parser()
    args = cli.parse_args()
    try:
        result = dispatch(args)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    except (ValueError, OSError, RecursionError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
