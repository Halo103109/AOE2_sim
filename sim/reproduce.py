"""Host offline debugging: compare verified sessions and extract minimal prefixes."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path

from .rules import Rules
from .session import Limits, ReplayError, Session
from .session.codec import decode, digest, encode, json_extra, require, unwrap

_START_ORDER = ("mode", "rules", "seed", "limit", "hz", "interval", "reverse", "book", "scenario")
_CONFIG_CATEGORY = {"limit_s": "limit", "hz": "hz", "interval": "interval", "seed": "seed"}


def _raw_bytes(source, limits):
    if isinstance(source, Path):
        require(source.is_file(), "expected a regular file")
        with source.open("rb") as stream:
            raw = stream.read(limits.bytes + 1)
        require(len(raw) <= limits.bytes, "session exceeds byte budget")
        return raw
    if isinstance(source, Session):
        return source.dumps()
    if isinstance(source, (bytes, str)):
        return source
    raise ReplayError("expected a Session, Path, or UTF-8 JSON recording")


def _verified(source, *, expected=None, limits=Limits(), at=None, factories=None):
    raw = _raw_bytes(source, limits)
    session = Session.loads(raw, limits=limits, expected=expected, at=at, factories=factories)
    envelope = decode(raw, limits)
    body = unwrap(envelope, expected)
    return session, body, envelope["sha256"]


def _rules_fingerprint(start):
    return Rules.from_dict(start["rules"]).fingerprint


def _limit_s(start):
    cfg = start["config"]
    if "limit_s" in cfg:
        return cfg["limit_s"]
    return 300 if start["mode"] == "scenario" else None


def _session_summary(session, body, sha256):
    turn = session.turn
    return dict(
        sha256=sha256,
        turns=len(body["frames"]),
        tick=turn.tick,
        status=turn.status,
        winners=list(turn.winners),
        seats=list(session.seats),
        external=list(session.external),
        mode=body["start"]["mode"],
        rules_fingerprint=_rules_fingerprint(body["start"]),
    )


def _diff_start(left, right, left_session, right_session):
    if encode(left) == encode(right):
        return None
    found = set()
    fields = []
    if left["mode"] != right["mode"]:
        found.add("mode")
        fields.append("start.mode")
    if encode(left["rules"]) != encode(right["rules"]):
        found.add("rules")
        fields.append("start.rules")
    if left["seed"] != right["seed"]:
        found.add("seed")
        fields.append("start.seed")
    if left["reverse"] != right["reverse"]:
        found.add("reverse")
        fields.append("start.reverse")
    if encode(left["interval"]) != encode(right["interval"]):
        found.add("interval")
        fields.append("start.interval")
    if encode(left["book"]) != encode(right["book"]):
        found.add("book")
        fields.append("start.book")
    if encode(left["config"]) != encode(right["config"]):
        lc, rc = left["config"], right["config"]
        if left["mode"] != right["mode"]:
            fields.append("start.config")
        else:
            changed = False
            for key in dict.fromkeys([*lc, *rc]):
                if (key in lc) != (key in rc) or encode(lc[key]) != encode(rc[key]):
                    changed = True
                    fields.append(f"start.config.{key}")
                    found.add(_CONFIG_CATEGORY.get(key, "scenario"))
            if not changed:
                fields.append("start.config")
                found.add("scenario")
    categories = [name for name in _START_ORDER if name in found]
    detail = dict(
        scope="start",
        kind=categories[0],
        categories=categories,
        fields=fields,
        turn=0,
        tick=0,
        seat=None,
        seats=[],
    )
    if "mode" in found:
        detail["left_mode"], detail["right_mode"] = left["mode"], right["mode"]
    if "rules" in found:
        detail["left_rules_fingerprint"] = _rules_fingerprint(left)
        detail["right_rules_fingerprint"] = _rules_fingerprint(right)
    if "seed" in found:
        detail["left_seed"], detail["right_seed"] = left["seed"], right["seed"]
    if "limit" in found:
        detail["left_limit_s"], detail["right_limit_s"] = _limit_s(left), _limit_s(right)
    if "hz" in found:
        detail["left_hz"], detail["right_hz"] = left_session.hz, right_session.hz
    if "interval" in found:
        detail["left_interval"], detail["right_interval"] = left["interval"], right["interval"]
    if "reverse" in found:
        detail["left_reverse"], detail["right_reverse"] = left["reverse"], right["reverse"]
    return detail


def _diff_seat_map(left_map, right_map):
    seats = sorted(int(k) for k in (left_map.keys() | right_map.keys()))
    return [k for k in seats if (str(k) in left_map) != (str(k) in right_map)
            or encode(left_map[str(k)]) != encode(right_map[str(k)])]


def _receipts_by_seat(raw):
    grouped = {}
    for seat, actor, reason in raw:
        grouped.setdefault(seat, []).append((actor, reason))
    return grouped


def _diff_checkpoint(left_cp, right_cp, *, scope, turn):
    if encode(left_cp) == encode(right_cp):
        return None
    aspects = []
    if left_cp["tick"] != right_cp["tick"]:
        aspects.append("tick")
    obs_seats = _diff_seat_map(left_cp["observations"], right_cp["observations"])
    if obs_seats or encode(left_cp["observations"]) != encode(right_cp["observations"]):
        aspects.append("observation")
    if left_cp["events"] != right_cp["events"]:
        aspects.append("events")
    if left_cp["state"] != right_cp["state"]:
        aspects.append("state")
    kind = aspects[0]
    seats = obs_seats if kind == "observation" else []
    seat = seats[0] if seats else None
    tick = min(left_cp["tick"], right_cp["tick"])
    detail = dict(
        scope=scope,
        kind=kind,
        aspects=aspects,
        turn=turn,
        tick=tick,
        left_tick=left_cp["tick"],
        right_tick=right_cp["tick"],
        seat=seat,
        seats=seats,
    )
    if kind == "observation" and seat is not None:
        detail["left_observation"] = left_cp["observations"].get(str(seat))
        detail["right_observation"] = right_cp["observations"].get(str(seat))
    return detail


def _diff_turn(left_row, right_row, *, turn, prev_tick):
    if encode(left_row) == encode(right_row):
        return None
    aspects = []
    if left_row["ticks"] != right_row["ticks"]:
        aspects.append("ticks")
    order_seats = _diff_seat_map(left_row["orders"], right_row["orders"])
    if order_seats or encode(left_row["orders"]) != encode(right_row["orders"]):
        aspects.append("orders")
    ext_seats = sorted(set(left_row["external"]) ^ set(right_row["external"]))
    if left_row["external"] != right_row["external"]:
        aspects.append("external")
    left_rcpt, right_rcpt = _receipts_by_seat(left_row["receipts"]), _receipts_by_seat(right_row["receipts"])
    rcpt_seats = [k for k in sorted(left_rcpt.keys() | right_rcpt.keys())
                  if left_rcpt.get(k, []) != right_rcpt.get(k, [])]
    if rcpt_seats or encode(left_row["receipts"]) != encode(right_row["receipts"]):
        aspects.append("receipts")
    cp_diff = _diff_checkpoint(left_row["checkpoint"], right_row["checkpoint"], scope="turn", turn=turn)
    if cp_diff is not None:
        aspects.extend(cp_diff["aspects"])

    kind = aspects[0]
    l_cp, r_cp = left_row["checkpoint"], right_row["checkpoint"]
    if kind in ("ticks", "orders", "external", "receipts"):
        tick = prev_tick
        seats = {"ticks": [], "orders": order_seats, "external": ext_seats, "receipts": rcpt_seats}[kind]
    else:
        tick = min(l_cp["tick"], r_cp["tick"])
        seats = cp_diff["seats"] if kind == "observation" else []
    seat = seats[0] if seats else None
    detail = dict(
        scope="turn",
        kind=kind,
        aspects=aspects,
        turn=turn,
        tick=tick,
        start_tick=prev_tick,
        left_tick=l_cp["tick"],
        right_tick=r_cp["tick"],
        left_ticks=left_row["ticks"],
        right_ticks=right_row["ticks"],
        seat=seat,
        seats=seats,
        left_external=list(left_row["external"]),
        right_external=list(right_row["external"]),
    )
    if kind == "orders" and seat is not None:
        l_batch = left_row["orders"].get(str(seat), [])
        r_batch = right_row["orders"].get(str(seat), [])
        detail.update(
            left_is_external=seat in left_row["external"],
            right_is_external=seat in right_row["external"],
            left_order_count=len(l_batch),
            right_order_count=len(r_batch),
            left_orders_digest=digest(l_batch),
            right_orders_digest=digest(r_batch),
        )
    elif kind == "receipts" and seat is not None:
        detail.update(
            left_receipt_count=len(left_rcpt.get(seat, ())),
            right_receipt_count=len(right_rcpt.get(seat, ())),
            left_receipts_digest=digest(left_rcpt.get(seat, ())),
            right_receipts_digest=digest(right_rcpt.get(seat, ())),
        )
    elif kind == "observation" and seat is not None:
        detail["left_observation"] = l_cp["observations"].get(str(seat))
        detail["right_observation"] = r_cp["observations"].get(str(seat))
    return detail


def _find_reconvergence(left_frames, right_frames, first_index):
    right_by_tick = {}
    for j in range(first_index, len(right_frames)):
        cp = right_frames[j]["checkpoint"]
        right_by_tick.setdefault(cp["tick"], (j, cp))
    for i in range(first_index, len(left_frames)):
        l_cp = left_frames[i]["checkpoint"]
        match = right_by_tick.get(l_cp["tick"])
        if match is None:
            continue
        j, r_cp = match
        if i == first_index and j == first_index:
            continue
        if l_cp["state"] == r_cp["state"] and l_cp["observations"] == r_cp["observations"]:
            return dict(
                tick=l_cp["tick"],
                left_turn=i + 1,
                right_turn=j + 1,
                events_same=l_cp["events"] == r_cp["events"],
            )
    return None


def _check_new_outputs(*paths):
    resolved = []
    for item in paths:
        if item is None:
            continue
        path = Path(item)
        if path.exists():
            raise FileExistsError("refusing to overwrite existing output file")
        resolved.append(path.resolve())
    if len(set(resolved)) != len(resolved):
        raise ValueError("output paths must be distinct")


def trim(source, at, *, expected=None, limits=Limits(), factories=None):
    """Verify the entire recording and return a valid Session prefix up to turn `at`."""
    session, _, _ = _verified(source, expected=expected, limits=limits, at=at, factories=factories)
    return session


def prefix(source, at, *, output=None, expected=None, limits=Limits(), factories=None):
    """Verify the entire recording, optionally save the shortest prefix to turn `at`, and summarize."""
    if output is not None:
        _check_new_outputs(output)
    short, body, source_sha256 = _verified(source, expected=expected, limits=limits,
                                           at=at, factories=factories)
    if output is not None:
        short.save(output)
    return dict(
        schema="sim.reproduce.prefix.v1",
        source_sha256=source_sha256,
        source_turns=len(body["frames"]),
        sha256=short.checksum,
        turn=asdict(short.turn),
        seats=list(short.seats),
        external=list(short.external),
        manual=list(short.manual),
        required=list(short.required),
        interval_ticks=short.interval_ticks,
        rules_fingerprint=_rules_fingerprint(body["start"]),
    )


def _slice(raw, session, total, at, *, limits, expected, factories):
    if at == total:
        return session
    return Session.loads(raw, limits=limits, expected=expected, at=at, factories=factories)


def compare(left, right, *, expected_left=None, expected_right=None, limits=Limits(),
            factories=None, right_factories=None, fork_out=None, left_out=None, right_out=None):
    """Compare two fully verified recordings and locate the earliest divergence."""
    _check_new_outputs(fork_out, left_out, right_out)
    r_factories = factories if right_factories is None else right_factories
    l_raw = _raw_bytes(left, limits)
    r_raw = _raw_bytes(right, limits)
    l_session, l_body, l_sha = _verified(l_raw, expected=expected_left, limits=limits,
                                         factories=factories)
    r_session, r_body, r_sha = _verified(r_raw, expected=expected_right, limits=limits,
                                         factories=r_factories)
    l_frames, r_frames = l_body["frames"], r_body["frames"]
    shared = min(len(l_frames), len(r_frames))

    first = _diff_start(l_body["start"], r_body["start"], l_session, r_session)
    reconverged_at = None
    if first is not None:
        common_turns = None
        min_left, min_right = 0, 0
    else:
        first = _diff_checkpoint(l_body["initial"], r_body["initial"], scope="initial", turn=0)
        if first is not None:
            common_turns = None
            min_left, min_right = 0, 0
        else:
            prev_tick = 0
            for index in range(shared):
                diff = _diff_turn(l_frames[index], r_frames[index], turn=index + 1,
                                  prev_tick=prev_tick)
                if diff is not None:
                    first = diff
                    common_turns = index
                    min_left = min_right = index + 1
                    reconverged_at = _find_reconvergence(l_frames, r_frames, index)
                    break
                prev_tick = l_frames[index]["checkpoint"]["tick"]
            else:
                if len(l_frames) != len(r_frames):
                    common_turns = shared
                    min_left = shared + (1 if len(l_frames) > shared else 0)
                    min_right = shared + (1 if len(r_frames) > shared else 0)
                    first = dict(
                        scope="length",
                        kind="length",
                        turn=shared + 1,
                        tick=prev_tick,
                        seat=None,
                        seats=[],
                        left_turns=len(l_frames),
                        right_turns=len(r_frames),
                    )
                elif l_body["external"] != r_body["external"]:
                    common_turns = shared
                    min_left = min_right = shared
                    seats = sorted(set(l_body["external"]) ^ set(r_body["external"]))
                    first = dict(
                        scope="final",
                        kind="external",
                        turn=shared,
                        tick=prev_tick,
                        seat=seats[0] if seats else None,
                        seats=seats,
                        left_external=list(l_body["external"]),
                        right_external=list(r_body["external"]),
                    )
                else:
                    common_turns = shared
                    min_left = min_right = shared
                    require(l_sha == r_sha, "verified recordings differ only in raw encoding")

    if fork_out is not None and common_turns is None:
        raise ValueError("no common prefix when recordings diverge at start or initial state")

    report = dict(
        schema="sim.reproduce.diff.v1",
        same=first is None,
        left=_session_summary(l_session, l_body, l_sha),
        right=_session_summary(r_session, r_body, r_sha),
        common_turns=common_turns,
        minimal_turns=dict(left=min_left, right=min_right),
        first=first,
        reconverged=reconverged_at is not None,
        reconverged_at=reconverged_at,
    )

    saved = {}
    if fork_out is not None:
        fork_session = _slice(l_raw, l_session, len(l_frames), common_turns,
                              limits=limits, expected=expected_left, factories=factories)
        saved["fork"] = dict(turns=common_turns, sha256=fork_session.save(fork_out))
    if left_out is not None:
        left_min = _slice(l_raw, l_session, len(l_frames), min_left,
                          limits=limits, expected=expected_left, factories=factories)
        saved["left"] = dict(turns=min_left, sha256=left_min.save(left_out))
    if right_out is not None:
        right_min = _slice(r_raw, r_session, len(r_frames), min_right,
                           limits=limits, expected=expected_right, factories=r_factories)
        saved["right"] = dict(turns=min_right, sha256=right_min.save(right_out))
    if saved:
        report["saved"] = saved
    return report


def _dump_json(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"),
                      default=json_extra)


def _write_report(path, value):
    with Path(path).open("xb") as stream:
        stream.write((_dump_json(value) + "\n").encode("utf8"))


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="action", required=True)

    cmp_cmd = sub.add_parser("compare", help="compare two verified recordings and find first divergence")
    cmp_cmd.add_argument("left", type=Path)
    cmp_cmd.add_argument("right", type=Path)
    cmp_cmd.add_argument("--expected-left", help="trusted content SHA-256 for left recording")
    cmp_cmd.add_argument("--expected-right", help="trusted content SHA-256 for right recording")
    cmp_cmd.add_argument("--fork-out", type=Path, help="new file for the shared prefix before divergence")
    cmp_cmd.add_argument("--left-out", type=Path, help="new file for shortest left prefix reaching divergence")
    cmp_cmd.add_argument("--right-out", type=Path, help="new file for shortest right prefix reaching divergence")
    cmp_cmd.add_argument("--output", type=Path, help="new file for the JSON diff report")

    pre_cmd = sub.add_parser("prefix", help="extract a verified prefix up to a target turn")
    pre_cmd.add_argument("input", type=Path)
    pre_cmd.add_argument("--at", type=int, required=True, help="decision turn index, 0 for initial state")
    pre_cmd.add_argument("--expected", help="trusted content SHA-256 for the source recording")
    pre_cmd.add_argument("--output", type=Path, help="new file for the verified prefix recording")

    args = cli.parse_args(argv)
    try:
        if args.action == "prefix":
            result = prefix(args.input, args.at, output=args.output, expected=args.expected)
            print(_dump_json(result))
            return
        _check_new_outputs(args.output, args.fork_out, args.left_out, args.right_out)
        result = compare(
            args.left, args.right,
            expected_left=args.expected_left, expected_right=args.expected_right,
            fork_out=args.fork_out, left_out=args.left_out, right_out=args.right_out,
        )
        if args.output is not None:
            _write_report(args.output, result)
        print(_dump_json(result))
        if not result["same"]:
            raise SystemExit(1)
    except (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
