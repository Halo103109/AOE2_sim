"""Reconcile burst segments with the damage that really happened.

Reads only events that a finished step has recorded. ``proposed`` is the damage of
resolved hits before the HP cap, ``actual`` is what the victims lost. Nothing is
predicted, and an unfinished burst or a shot still in flight is listed as such.

    python -m sim.burst_report sim/examples/bursts.json --hz 10
"""
from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping
import json
from math import fsum, isclose
from pathlib import Path


def _segment(index, due, shots):
    return dict(segment=index, due_tick=due, shots=shots, status="pending", fire_tick=None,
                hit=0, missed=0, in_flight=0, other_hits=0, proposed=[], actual=[], overkill=[], kills=0)


def report(events: Iterable[Mapping]) -> dict:
    """Per-segment ledger plus every contradiction found. ``ok`` means none was found."""
    if isinstance(events, (str, bytes, Mapping)) or not isinstance(events, Iterable):
        raise ValueError("events must be an iterable of event mappings")
    bursts, fires, issues, health = {}, {}, [], {}

    def segment(event):
        key = event["actor"], event["burst"]
        rows = bursts[key]["segments"] if key in bursts else ()
        if event["segment"] < len(rows):
            return bursts[key], rows[event["segment"]]
        issues.append(f"tick {event['tick']}: {event['event']} of unknown segment {(*key, event['segment'])}")
        return None, None

    def sent(event):
        burst, row = segment(event)
        if row is None:
            return
        if row["status"] != "pending":
            issues.append(f"tick {event['tick']}: segment {event['segment']} left twice")
        if (event["tick"], event["shots"], event["target"]) != (row["due_tick"], row["shots"], burst["target"]):
            issues.append(f"tick {event['tick']}: segment {event['segment']} differs from its plan")
        row.update(status="sent", fire_tick=event["tick"])

    for event in events:
        kind, uid = event["event"], event["actor"]
        if kind == "spawn":
            # Work on a foundation changes HP without an event.
            health[uid] = None if event["foundation"] else event["hp"]
        elif kind == "researched":
            health = dict.fromkeys(health)
        elif kind in ("regen", "repaired"):
            health[uid] = event["hp"]
        elif kind == "heal":
            health[event["target"]] = event["hp"]
        elif kind == "burst":
            key = uid, event["burst"]
            if key in bursts:
                issues.append(f"tick {event['tick']}: burst {key} began twice")
            bursts[key] = dict(actor=uid, burst=event["burst"], weapon=event["weapon"], target=event["target"],
                               interrupt=event["interrupt"], end=None, end_tick=None,
                               segments=[_segment(i, *row) for i, row in
                                         enumerate(zip(event["due"], event["shots"]))])
            # The first segment is fired just before its burst is announced.
            if key in fires:
                sent(fires.pop(key))
        elif kind == "fire" and "burst" in event:
            key = uid, event["burst"]
            if event["segment"] == 0 and key not in bursts:
                fires[key] = event
            else:
                sent(event)
        elif kind == "burst_skip":
            _, row = segment(event)
            if row is not None:
                row["status"] = "forfeited: " + event["reason"]
        elif kind == "burst_end":
            burst = bursts.get((uid, event["burst"]))
            if burst is None or burst["end"]:
                issues.append(f"tick {event['tick']}: unexpected end of burst {event['burst']}")
                continue
            burst.update(end=event["reason"], end_tick=event["tick"])
            for row in burst["segments"]:
                if row["status"] == "pending":
                    row["status"] = "cancelled"
            states = [row["status"].partition(":")[0] for row in burst["segments"]]
            if any(states.count(name) != event[name] for name in ("sent", "forfeited", "cancelled")):
                issues.append(f"tick {event['tick']}: burst {event['burst']} miscounts its segments")
        elif kind == "miss" and "burst" in event:
            _, row = segment(event)
            if row is not None:
                row["missed"] += 1
        elif kind == "damage":
            before, victim = health.get(event["target"]), event["target"]
            if before is not None and not isclose(before-event["damage"], event["hp"], abs_tol=1e-6):
                issues.append(f"tick {event['tick']}: HP of {victim} does not match its damage")
            health[victim] = event["hp"]
            if "burst" not in event:
                continue
            burst, row = segment(event)
            if row is None:
                continue
            direct = victim == burst["target"] and not event.get("splash", False)
            row["hit" if direct else "other_hits"] += 1
            row["proposed"].append(event["damage"]+event["overkill"])
            row["actual"].append(event["damage"])
            row["overkill"].append(event["overkill"])
            row["kills"] += bool(event["damage"] and event["hp"] == 0)

    issues += [f"fire of unannounced burst {key}" for key in fires]
    rows = [row for burst in bursts.values() for row in burst["segments"]]
    for row in rows:
        for name in ("proposed", "actual", "overkill"):
            row[name] = fsum(row[name])
        if row["status"] == "sent":
            row["in_flight"] = row["shots"]-row["hit"]-row["missed"]
        if row["in_flight"] < 0 or row["status"] != "sent" and (row["hit"] or row["missed"]):
            issues.append(f"segment {row['segment']} due at tick {row['due_tick']} resolved more shots than it sent")
    totals = {name: fsum(row[name] for row in rows) for name in ("proposed", "actual", "overkill")}
    totals.update({name: sum(row[name] for row in rows) for name in ("hit", "missed", "in_flight",
                                                                     "other_hits", "kills")})
    totals.update(bursts=len(bursts), open=sum(b["end"] is None for b in bursts.values()),
                  shots=sum(row["shots"] for row in rows if row["status"] == "sent"))
    return dict(ok=not issues, issues=issues, totals=totals, bursts=list(bursts.values()))


def main(argv=None):
    from . import scenario
    parser = argparse.ArgumentParser(prog="python -m sim.burst_report", description=__doc__.splitlines()[0])
    parser.add_argument("scenario", type=Path, help="A sim.scenario.v1 file.")
    parser.add_argument("--hz", type=int, help="Override the ticks per second.")
    args = parser.parse_args(argv)
    config = json.loads(args.scenario.read_text(encoding="utf8"))
    if args.hz is not None:
        config["hz"] = args.hz
    world = scenario.reset(config)
    while world.outcome is None:
        world.step()
    result = report(world.events)
    result.update(hz=world.hz, tick=world.tick, checksum=world.checksum(),
                  units=[dict(id=u.id, owner=u.owner, kind=u.kind, hp=u.hp) for u in world.units.values()])
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
