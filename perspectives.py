"""Multi-seat public timeline export on top of verified Session.replay streams."""
from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

from .rules import integer
from .session import Frame, Limits, ReplayError, Session

SCHEMA = "sim.perspective.v1"
MODES = ("full", "delta")
__all__ = [
    "MODES",
    "SCHEMA",
    "expand",
    "export_seat",
    "export_seats",
    "timeline",
    "write_perspective",
    "write_perspectives",
]
_VIEW_SCALARS = (
    "tick", "hz", "owner", "allies", "stock", "age", "pop", "limit", "techs",
    "building_workers", "active_players", "pop_cap", "civ", "disabled",
)
_VIEW_COLLECTIONS = ("own", "visible", "memory", "resources")


def _check_mode(mode):
    if type(mode) is not str or mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    return mode


def _check_limits(limits):
    if not isinstance(limits, Limits):
        raise TypeError("limits must be a Limits instance")
    return limits


def _check_factories(factories):
    if factories is not None and not isinstance(factories, Mapping):
        raise TypeError("factories must map mode names to callables")
    return factories


def _normalize_seats(seats):
    if isinstance(seats, (str, bytes, Mapping)) or not isinstance(seats, Iterable):
        raise TypeError("seats must be a non-empty iterable of positive seat IDs")
    ids = tuple(integer(seat, 1) for seat in seats)
    if not ids:
        raise ValueError("expected at least one seat ID")
    if len(set(ids)) != len(ids):
        raise ValueError("seat IDs must be distinct")
    return tuple(sorted(ids))


def _serialize_step(step):
    return dict(index=step.index, tick=step.tick, time=step.time,
                status=step.status, winners=list(step.winners))


def _serialize_order(order):
    return dict(actor=order.actor, verb=order.verb, target=order.target,
                point=None if order.point is None else list(order.point), item=order.item)


def _serialize_receipt(receipt):
    return dict(actor=receipt.actor, verb=receipt.verb,
                accepted=receipt.accepted, reason=receipt.reason)


def _serialize_own(unit):
    return dict(
        id=unit.id, kind=unit.kind, pos=list(unit.pos), hp=unit.hp,
        order=_serialize_order(unit.order), ready=unit.ready, inside=unit.inside,
        capacity_used=unit.capacity_used, finished=unit.finished, queue=list(unit.queue),
        cargo=unit.cargo, cargo_kind=unit.cargo_kind, resource_id=unit.resource_id,
    )


def _serialize_contact(contact):
    return dict(
        id=contact.id, owner=contact.owner, kind=contact.kind, pos=list(contact.pos),
        hp=contact.hp, tick=contact.tick, finished=contact.finished,
    )


def _serialize_resource(row):
    handle, kind, pos, amount, medium, tick = row
    return dict(id=handle, kind=kind, pos=list(pos), amount=amount, medium=medium, tick=tick)


def _serialize_view(view):
    return dict(
        tick=view.tick, hz=view.hz, owner=view.owner, allies=list(view.allies),
        stock=list(view.stock), age=view.age, pop=view.pop, limit=view.limit,
        techs=list(view.techs), own=[_serialize_own(u) for u in view.own],
        visible=[_serialize_contact(c) for c in view.visible],
        memory=[_serialize_contact(c) for c in view.memory],
        resources=[_serialize_resource(r) for r in view.resources],
        building_workers=list(view.building_workers),
        active_players=list(view.active_players),
        pop_cap=view.pop_cap, civ=view.civ, disabled=list(view.disabled),
    )


def _diff_collection(prev_items, curr_items):
    prev_by_id = {item["id"]: item for item in prev_items}
    curr_by_id = {item["id"]: item for item in curr_items}
    added = [deepcopy(item) for item in curr_items if item["id"] not in prev_by_id]
    removed = [item["id"] for item in prev_items if item["id"] not in curr_by_id]
    updated = []
    for item in curr_items:
        old = prev_by_id.get(item["id"])
        if old is not None and item != old:
            patch = {"id": item["id"]}
            for key, value in item.items():
                if key != "id" and value != old[key]:
                    patch[key] = deepcopy(value)
            updated.append(patch)
    expected_order = [item["id"] for item in curr_items]
    rebuilt_order = [item["id"] for item in prev_items if item["id"] in curr_by_id]
    rebuilt_order.extend(item["id"] for item in added)
    patch = {}
    if added:
        patch["added"] = added
    if updated:
        patch["updated"] = updated
    if removed:
        patch["removed"] = removed
    if rebuilt_order != expected_order:
        patch["order"] = expected_order
    return patch


def _apply_collection_diff(prev_items, patch):
    removed = set(patch.get("removed", ()))
    items = [deepcopy(item) for item in prev_items if item["id"] not in removed]
    by_id = {item["id"]: item for item in items}
    for update in patch.get("updated", ()):
        target = by_id[update["id"]]
        for key, value in update.items():
            if key != "id":
                target[key] = deepcopy(value)
    for item in patch.get("added", ()):
        copy = deepcopy(item)
        items.append(copy)
        by_id[copy["id"]] = copy
    order = patch.get("order")
    if order is not None:
        items = [by_id[item_id] for item_id in order]
    return items


def _diff_view(prev_view, curr_view):
    delta = {}
    for key in _VIEW_SCALARS:
        if curr_view[key] != prev_view[key]:
            delta[key] = deepcopy(curr_view[key])
    for key in _VIEW_COLLECTIONS:
        patch = _diff_collection(prev_view[key], curr_view[key])
        if patch:
            delta[key] = patch
    return delta


def _apply_view_delta(prev_view, view_delta):
    view = deepcopy(prev_view)
    for key in _VIEW_SCALARS:
        if key in view_delta:
            view[key] = deepcopy(view_delta[key])
    for key in _VIEW_COLLECTIONS:
        if key in view_delta:
            view[key] = _apply_collection_diff(view[key], view_delta[key])
    return view


def _contact_note(contact, allies):
    return {
        "id": contact["id"],
        "owner": contact["owner"],
        "enemy": contact["owner"] not in allies,
        "kind": contact["kind"],
        "pos": list(contact["pos"]),
        "hp": contact["hp"],
        "finished": contact["finished"],
    }


def _frame_changes(prev_view, curr_view, seen_contacts):
    changes = {}
    allies = set(curr_view["allies"])

    if prev_view is not None:
        stock_delta = [b - a for a, b in zip(prev_view["stock"], curr_view["stock"])]
        if any(stock_delta):
            changes["stock_delta"] = stock_delta

    prev_res = {r["id"]: r for r in prev_view["resources"]} if prev_view is not None else {}
    resources_discovered = []
    resources_changed = []
    resources_depleted = []
    for res in curr_view["resources"]:
        old = prev_res.get(res["id"])
        if old is None:
            resources_discovered.append(deepcopy(res))
        elif res["amount"] != old["amount"]:
            resources_changed.append({
                "id": res["id"],
                "kind": res["kind"],
                "pos": list(res["pos"]),
                "previous_amount": old["amount"],
                "amount": res["amount"],
                "delta": res["amount"] - old["amount"],
                "medium": res["medium"],
                "tick": res["tick"],
            })
            if old["amount"] > 0 and res["amount"] == 0:
                resources_depleted.append(res["id"])
    if resources_discovered:
        changes["resources_discovered"] = resources_discovered
    if resources_changed:
        changes["resources_changed"] = resources_changed
    if resources_depleted:
        changes["resources_depleted"] = resources_depleted

    prev_vis = {c["id"]: c for c in prev_view["visible"]} if prev_view is not None else {}
    prev_mem = {c["id"]: c for c in prev_view["memory"]} if prev_view is not None else {}
    curr_vis = {c["id"]: c for c in curr_view["visible"]}
    curr_mem = {c["id"]: c for c in curr_view["memory"]}

    enemies_visible = [c["id"] for c in curr_view["visible"] if c["owner"] not in allies]
    if enemies_visible:
        changes["enemies_visible"] = enemies_visible

    discovered = []
    rediscovered = []
    for cid, contact in curr_vis.items():
        if cid not in prev_vis:
            note = _contact_note(contact, allies)
            if cid in seen_contacts:
                rediscovered.append(note)
            else:
                discovered.append(note)

    disappeared = []
    for cid, contact in prev_vis.items():
        if cid not in curr_vis:
            in_memory = cid in curr_mem
            disappeared.append({
                "id": cid,
                "owner": contact["owner"],
                "enemy": contact["owner"] not in allies,
                "kind": contact["kind"],
                "last_pos": list(curr_mem[cid]["pos"] if in_memory else contact["pos"]),
                "in_memory": in_memory,
            })

    memory_cleared = []
    for cid, contact in prev_mem.items():
        if cid not in curr_vis and cid not in curr_mem:
            memory_cleared.append({
                "id": cid,
                "owner": contact["owner"],
                "enemy": contact["owner"] not in allies,
                "kind": contact["kind"],
                "last_pos": list(contact["pos"]),
            })

    if discovered:
        changes["contacts_discovered"] = discovered
    if rediscovered:
        changes["contacts_rediscovered"] = rediscovered
    if disappeared:
        changes["contacts_disappeared"] = disappeared
    if memory_cleared:
        changes["memory_cleared"] = memory_cleared

    construction = {}
    if curr_view["building_workers"]:
        construction["building_workers"] = list(curr_view["building_workers"])
    visible_foundations = [c["id"] for c in curr_view["visible"] if not c["finished"]]
    if visible_foundations:
        construction["visible_foundations"] = visible_foundations
    own_foundations = [u["id"] for u in curr_view["own"] if not u["finished"]]
    if own_foundations:
        construction["own_foundations"] = own_foundations
    prev_unfinished = {
        c["id"] for c in (*prev_vis.values(), *prev_mem.values()) if not c["finished"]
    }
    completed_visible = [
        c["id"] for c in curr_view["visible"] if c["finished"] and c["id"] in prev_unfinished
    ]
    if completed_visible:
        construction["completed_visible"] = completed_visible
    if construction:
        changes["construction"] = construction

    seen_contacts.update(curr_vis)
    return changes


def timeline(frames, *, mode="full"):
    """Build one seat's public timeline document solely from its own verified Frames."""
    _check_mode(mode)
    frames = tuple(frames)
    if not frames or not all(isinstance(frame, Frame) for frame in frames):
        raise ValueError("expected a non-empty sequence of Frame objects")
    seat = frames[0].view.owner
    for expected_index, frame in enumerate(frames):
        if frame.view.owner != seat:
            raise ValueError("frames must belong to a single seat")
        if frame.step.index != expected_index:
            raise ValueError("frames must start at index 0 and increase by 1")

    seen_contacts = set()
    seen_enemies = set()
    rejected_reasons = Counter()
    total_orders = 0
    total_accepted = 0
    total_rejected = 0
    rediscovered_count = 0
    lost_count = 0
    construction_frames = 0

    records = []
    prev_view = None
    prev_active = None
    first_view = None
    last_view = None

    for index, frame in enumerate(frames):
        view = _serialize_view(frame.view)
        if first_view is None:
            first_view = view
        last_view = view
        orders = [_serialize_order(o) for o in frame.orders]
        receipts = [_serialize_receipt(r) for r in frame.receipts]
        changes = _frame_changes(prev_view, view, seen_contacts)

        total_orders += len(orders)
        for receipt in receipts:
            if receipt["accepted"]:
                total_accepted += 1
            else:
                total_rejected += 1
                rejected_reasons[receipt["reason"]] += 1
        for note in changes.get("contacts_discovered", ()):
            if note["enemy"]:
                seen_enemies.add(note["id"])
        rediscovered_count += len(changes.get("contacts_rediscovered", ()))
        lost_count += len(changes.get("contacts_disappeared", ()))
        construction = changes.get("construction", {})
        if construction.get("building_workers") or construction.get("visible_foundations"):
            construction_frames += 1

        step = _serialize_step(frame.step)
        if mode == "full":
            records.append({
                "step": step,
                "active": frame.active,
                "orders": orders,
                "receipts": receipts,
                "view": view,
                "changes": changes,
            })
        elif index == 0:
            entry = {"step": step, "active": frame.active, "view": view}
            if orders:
                entry["orders"] = orders
            if receipts:
                entry["receipts"] = receipts
            if changes:
                entry["changes"] = changes
            records.append(entry)
        else:
            entry = {"step": step}
            if frame.active != prev_active:
                entry["active"] = frame.active
            if orders:
                entry["orders"] = orders
            if receipts:
                entry["receipts"] = receipts
            view_delta = _diff_view(prev_view, view)
            if view_delta:
                entry["view_delta"] = view_delta
            if changes:
                entry["changes"] = changes
            records.append(entry)

        prev_view = view
        prev_active = frame.active

    return {
        "schema": SCHEMA,
        "mode": mode,
        "seat": seat,
        "hz": first_view["hz"],
        "civ": first_view["civ"],
        "allies": list(first_view["allies"]),
        "disabled": list(first_view["disabled"]),
        "pop_cap": first_view["pop_cap"],
        "frame_count": len(records),
        "summary": {
            "final_step": _serialize_step(frames[-1].step),
            "active": frames[-1].active,
            "orders": total_orders,
            "accepted": total_accepted,
            "rejected": total_rejected,
            "rejected_reasons": dict(sorted(rejected_reasons.items())),
            "discovered_contacts": len(seen_contacts),
            "discovered_enemies": len(seen_enemies),
            "rediscovered_contacts": rediscovered_count,
            "lost_contacts": lost_count,
            "visible_construction_frames": construction_frames,
            "known_resources": len(last_view["resources"]),
            "initial_stock": list(first_view["stock"]),
            "final_stock": list(last_view["stock"]),
        },
        "frames": records,
    }


def expand(document):
    """Expand a delta sim.perspective.v1 document back into full frames."""
    if not isinstance(document, Mapping) or document.get("schema") != SCHEMA:
        raise ValueError("expected a sim.perspective.v1 document")
    mode = _check_mode(document.get("mode"))
    if mode == "full":
        return deepcopy(dict(document))
    raw_frames = document.get("frames")
    if not isinstance(raw_frames, list) or not raw_frames or "view" not in raw_frames[0]:
        raise ValueError("invalid delta perspective frames")

    full_frames = []
    current_view = None
    current_active = None
    for index, entry in enumerate(raw_frames):
        if index == 0:
            current_view = deepcopy(entry["view"])
            current_active = entry["active"]
        else:
            if "view_delta" in entry:
                current_view = _apply_view_delta(current_view, entry["view_delta"])
            if "active" in entry:
                current_active = entry["active"]
        full_frames.append({
            "step": deepcopy(entry["step"]),
            "active": current_active,
            "orders": deepcopy(entry.get("orders", [])),
            "receipts": deepcopy(entry.get("receipts", [])),
            "view": deepcopy(current_view),
            "changes": deepcopy(entry.get("changes", {})),
        })
    result = deepcopy(dict(document))
    result["mode"] = "full"
    result["frames"] = full_frames
    return result


def export_seat(path, seat, *, mode="full", expected=None, limits=Limits(), factories=None):
    """Verify a saved sim.session.v1 recording and export one seat's public timeline."""
    seat = integer(seat, 1)
    _check_mode(mode)
    _check_limits(limits)
    _check_factories(factories)
    frames = Session.replay(path, seat, expected=expected, limits=limits, factories=factories)
    return timeline(frames, mode=mode)


def export_seats(path, seats, *, mode="full", expected=None, limits=Limits(), factories=None):
    """Verify a saved sim.session.v1 recording and export independent timelines per seat."""
    seat_ids = _normalize_seats(seats)
    _check_mode(mode)
    _check_limits(limits)
    _check_factories(factories)
    return {
        seat: timeline(
            Session.replay(path, seat, expected=expected, limits=limits, factories=factories),
            mode=mode,
        )
        for seat in seat_ids
    }


def _encode_document(document):
    return (
        json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
    ).encode("utf8")


def write_perspective(path, seat, output, *, mode="full", expected=None, limits=Limits(),
                      factories=None):
    """Verify first, then write a single seat's public timeline without overwriting."""
    doc = export_seat(path, seat, mode=mode, expected=expected, limits=limits, factories=factories)
    blob = _encode_document(doc)
    target = Path(output)
    if target.is_symlink() or target.exists():
        raise FileExistsError(f"output already exists: {target}")
    created = False
    try:
        with target.open("xb") as stream:
            created = True
            stream.write(blob)
    except Exception:
        if created:
            target.unlink(missing_ok=True)
        raise
    return target


def write_perspectives(path, seats, out_dir, *, mode="full", expected=None, limits=Limits(),
                       factories=None):
    """Verify all seats first, then write one file per seat into out_dir with no overwrites."""
    if out_dir is None or str(out_dir) == "":
        raise ValueError("out_dir must be explicitly specified")
    docs = export_seats(
        path, seats, mode=mode, expected=expected, limits=limits, factories=factories
    )
    encoded = {seat: _encode_document(doc) for seat, doc in docs.items()}

    directory = Path(out_dir)
    if directory.is_symlink():
        raise ValueError("out_dir must not be a symlink")
    if directory.exists() and not directory.is_dir():
        raise NotADirectoryError(f"out_dir is not a directory: {directory}")

    targets = {seat: directory / f"seat-{seat}.json" for seat in encoded}
    for target in targets.values():
        if target.is_symlink() or target.exists():
            raise FileExistsError(f"output already exists: {target}")

    created_dirs = []
    written = []
    try:
        if not directory.exists():
            missing = []
            current = directory
            while not current.exists():
                missing.append(current)
                if current.parent == current:
                    break
                current = current.parent
            for folder in reversed(missing):
                folder.mkdir(exist_ok=False)
                created_dirs.append(folder)
        for seat, target in targets.items():
            with target.open("xb") as stream:
                written.append(target)
                stream.write(encoded[seat])
    except Exception:
        for created in written:
            created.unlink(missing_ok=True)
        for folder in reversed(created_dirs):
            try:
                folder.rmdir()
            except OSError:
                pass
        raise
    return targets


def _parse_seat_args(raw_values):
    parsed = []
    for raw in raw_values:
        parts = [part.strip() for part in raw.split(",")]
        if not parts or any(not part for part in parts):
            raise ValueError(f"invalid seat specification: {raw!r}")
        for part in parts:
            if not (part.isascii() and part.isdigit()):
                raise ValueError(f"invalid seat ID: {part!r}")
            seat = integer(int(part), 1)
            if str(seat) != part:
                raise ValueError(f"invalid seat ID: {part!r}")
            parsed.append(seat)
    return _normalize_seats(parsed)


def _limits_from_args(args):
    overrides = {}
    for attr, field_name in (
        ("max_bytes", "bytes"),
        ("max_frames", "frames"),
        ("max_ticks", "ticks"),
        ("max_orders", "orders"),
        ("max_entities", "entities"),
    ):
        value = getattr(args, attr)
        if value is not None:
            overrides[field_name] = integer(value, 1)
    return replace(Limits(), **overrides) if overrides else Limits()


def _print_json(value):
    print(json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")))


def main(argv=None):
    cli = argparse.ArgumentParser(
        prog="python3 -m sim.perspectives",
        description="Export verified per-seat public timelines from a local sim.session.v1 recording.",
    )
    cli.add_argument("input", type=Path, help="saved sim.session.v1 archive file")
    cli.add_argument(
        "--seats", "--seat", dest="seats", action="append", required=True,
        help="positive seat ID or comma-separated IDs (repeatable)",
    )
    cli.add_argument(
        "--mode", choices=MODES, default="full",
        help="export full frames or compact lossless deltas (default: full)",
    )
    dest = cli.add_mutually_exclusive_group()
    dest.add_argument(
        "--out-dir", type=Path,
        help="explicit directory for seat-<id>.json files (required for multiple seats)",
    )
    dest.add_argument(
        "--out", type=Path,
        help="single output JSON file (allowed only when exporting one seat)",
    )
    cli.add_argument("--expected", help="trusted content SHA-256 from Session.save")
    cli.add_argument("--max-bytes", type=int, help="override Limits.bytes budget")
    cli.add_argument("--max-frames", type=int, help="override Limits.frames budget")
    cli.add_argument("--max-ticks", type=int, help="override Limits.ticks budget")
    cli.add_argument("--max-orders", type=int, help="override Limits.orders budget")
    cli.add_argument("--max-entities", type=int, help="override Limits.entities budget")
    args = cli.parse_args(argv)
    try:
        seats = _parse_seat_args(args.seats)
        limits = _limits_from_args(args)
        if args.out_dir is not None:
            targets = write_perspectives(
                args.input, seats, args.out_dir,
                mode=args.mode, expected=args.expected, limits=limits,
            )
            _print_json({
                "schema": SCHEMA,
                "mode": args.mode,
                "written": [
                    {"seat": seat, "path": str(target)}
                    for seat, target in targets.items()
                ],
            })
            return
        if args.out is not None:
            if len(seats) != 1:
                raise ValueError("--out only supports one seat; use --out-dir for multiple seats")
            target = write_perspective(
                args.input, seats[0], args.out,
                mode=args.mode, expected=args.expected, limits=limits,
            )
            _print_json({
                "schema": SCHEMA,
                "mode": args.mode,
                "written": [{"seat": seats[0], "path": str(target)}],
            })
            return
        if len(seats) != 1:
            raise ValueError("exporting multiple seats requires an explicit --out-dir")
        doc = export_seat(
            args.input, seats[0],
            mode=args.mode, expected=args.expected, limits=limits,
        )
        _print_json(doc)
    except (OSError, ValueError, TypeError, ReplayError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
