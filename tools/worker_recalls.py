"""Audit villager recall attempts from an ordered, full referee trace, offline.

A gather target here is the referee node in World.events, never a seat handle.
A prior resource depletion record says nothing about what a player or its script could see.
There is no policy callback, attribution to an AI, or admission by inference.
"""
import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sys

from sim.rules import digest


RESOURCES = {"minerals": ("gold", "stone"), "gold": ("gold",), "stone": ("stone",), "wood": ("wood",)}


def _int(value, minimum=None):
    if type(value) is not int or (minimum is not None and value < minimum):
        raise ValueError("invalid trace integer")
    return value


def _text(value):
    if not isinstance(value, str) or not value:
        raise ValueError("missing event field")
    return value


def _totals():
    return dict(gathers=0, after_depletion=0, workers=0, recalled=0, sent_again=0,
                next_event=dict(board=0, move=0, idle=0, attack=0, gather=0, delivery=0, lost=0, other=0, pending=0),
                recalled_with_delivery=0, outcomes=dict(entered=0, full=0, stopped=0, replaced=0, lost=0, pending=0),
                arrivals=dict(entered=0, full=0, workers_full=0))


@dataclass
class _Worker:
    """At most one open gather, recall or candidate repeat. State never crosses a seat."""
    totals: dict
    counted: bool = False
    counted_full: bool = False
    site: int = 0
    host: int = 0
    stopped: bool = False
    delivered: bool = False
    entered_at: int = -1

    def reset(self):
        self.site = self.host = 0
        self.stopped = self.delivered = False
        self.entered_at = -1

    def close(self, outcome):
        self.totals["outcomes"][outcome] += 1
        self.reset()

    def next_event(self, kind):
        if self.site and not self.host and not self.stopped:
            self.totals["next_event"][kind] += 1

    def order(self, verb, target, depleted):
        if verb in ("stance", "hold_inside", "rally", "tribute"):
            return
        self.next_event(verb if verb in ("board", "move", "idle", "attack", "gather") else "other")
        if self.host:
            if verb == "idle":
                site = self.site
                repeat = not self.delivered
                self.close("stopped")
                if repeat:
                    self.stopped, self.site = True, site
                return
            self.close("replaced")
        elif verb == "board" and self.site and not self.stopped:
            self.host = target
            self.totals["recalled"] += 1
            return

        repeat = self.stopped and target == self.site
        self.reset()
        if verb != "gather":
            return
        self.totals["gathers"] += 1
        if target in depleted:
            self.site = target
            self.totals["after_depletion"] += 1
            if not self.counted:
                self.totals["workers"] += 1
                self.counted = True
            if repeat:
                self.totals["sent_again"] += 1

    def observe(self, row):
        name = row["event"]
        if name in ("boarded", "full"):
            self.next_event("other")
            carrier = _int(row.get("carrier"), 1)
            if self.host and carrier != self.host:
                raise ValueError("arrival at a different carrier")
            outcome = "entered" if name == "boarded" else "full"
            # Count physical results in this window, including orders issued before it.
            self.totals["arrivals"][outcome] += 1
            if outcome == "full" and not self.counted_full:
                self.totals["arrivals"]["workers_full"] += 1
                self.counted_full = True
            if self.host:
                paid = self.delivered
                self.close(outcome)
                # Only a successful admission can own a subsequent same-tick deposit.
                if outcome == "entered" and not paid:
                    self.entered_at = row["tick"]
            else:
                self.reset()
        elif name == "delivery":
            self.next_event("delivery")
            _int(row.get("amount"), 1)
            if (self.host and not self.delivered) or self.entered_at == row["tick"]:
                self.totals["recalled_with_delivery"] += 1
            if self.host:
                self.delivered = True
            else:
                self.reset()
        elif name in ("death", "removed", "unloaded"):
            self.next_event("other" if name == "unloaded" else "lost")
            if self.host:
                self.close("replaced" if name == "unloaded" else "lost")
            else:
                self.reset()


def _bounds(record, start, end):
    if not isinstance(record, dict):
        raise ValueError("expected observation summary")
    ledger = record.get("reconciliation")
    if (record.get("schema") != "sim.research.worker_windows.v1" or record.get("role") != "referee"
            or record.get("training_eligible") is not False or _int(record.get("from_tick")) != 0
            or record.get("status") not in ("win", "draw", "timeout", "observation_limit")
            or not isinstance(ledger, dict) or ledger.get("ok") is not True or ledger.get("state_ok") is not True):
        raise ValueError("expected a reconciled observation from the start")
    _int(record.get("event_count"), 1)
    _int(record.get("hz"), 1)
    limit = _int(record.get("tick"), 0) + 1
    end = limit if end is None else _int(end)
    if not _int(start, 0) < end <= limit:
        raise ValueError("invalid half-open observation interval")
    return end


def analyze(events, record, *, from_tick=0, until_tick=None, resource="minerals"):
    """Verify *all* events. Only count chains starting and observed in [from_tick, until_tick)."""
    end = _bounds(record, from_tick, until_tick)
    if not isinstance(resource, str) or resource not in RESOURCES:
        raise ValueError("unknown resource filter")
    selected = RESOURCES[resource]
    fingerprint = sha256()
    owners, workers, totals = {}, {}, {}
    depleted = set()
    previous = count = 0
    for count, row in enumerate(events, 1):
        if not isinstance(row, dict):
            raise ValueError("invalid event")
        tick = _int(row.get("tick"), previous)
        if tick > record["tick"]:
            raise ValueError("event past observation")
        previous = tick
        name = _text(row.get("event"))
        uid = _int(row.get("actor"))
        fingerprint.update(bytes.fromhex(digest(row)))
        if name == "spawn":
            owner = _int(row.get("owner"), 1)
            if uid <= 0 or uid in owners:
                raise ValueError("invalid spawn")
            owners[uid] = owner
            kind = _text(row.get("kind_name"))
            if tick < end:
                if owner not in totals:
                    totals[owner] = _totals()
                if kind == "villager":
                    workers[uid] = _Worker(totals[owner])
        elif name == "harvest_depleted":
            if _text(row.get("resource")) in selected:
                if uid >= 0:
                    raise ValueError("invalid resource")
                depleted.add(uid)
        elif name == "accepted":
            owner = _int(row.get("owner"), 1)
            verb = _text(row.get("verb"))
            target = _int(row.get("target"))
            if row.get("reason", "") != "":
                raise ValueError("refusal recorded as accepted")
            if uid < 0:
                # Livestock move/idle uses a *seat-local* negative actor handle.
                # It must never join either the worker or the referee resource index.
                if verb not in ("move", "idle") or target or row.get("item", ""):
                    raise ValueError("invalid livestock command")
                continue
            if owners.get(uid) != owner:
                raise ValueError("unknown actor or owner mismatch")
            if (verb == "gather" and target >= 0) or (verb == "board" and target not in owners):
                raise ValueError("invalid gather or board target")
            if from_tick <= tick < end and uid in workers:
                workers[uid].order(verb, target, depleted)
        elif from_tick <= tick < end and uid in workers:
            workers[uid].observe(row)

    if count != record["event_count"] or fingerprint.hexdigest() != record.get("events"):
        raise ValueError("ordered event stream does not match the summary")
    for worker in workers.values():
        worker.next_event("pending")
        if worker.host:
            worker.close("pending")
    return dict(schema="sim.research.worker_recalls.v1", role="referee", training_eligible=False, calibrated=False,
                from_tick=from_tick, until_tick=end, verified_events=count, resource=resource,
                seats={str(k): totals[k] for k in sorted(totals)})


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = value
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("events", type=Path, help="full referee events, one JSON object per line")
    ap.add_argument("record", type=Path, help="matching worker_windows summary from tick zero")
    ap.add_argument("--resource", choices=tuple(RESOURCES), default="minerals")
    ap.add_argument("--from-tick", type=int, default=0)
    ap.add_argument("--until-tick", type=int, help="exclusive, defaults to the final tick plus one")
    args = ap.parse_args(argv)
    try:
        record = json.loads(args.record.read_text(encoding="utf8"), object_pairs_hook=_unique)
        with args.events.open(encoding="utf8") as stream:
            rows = (json.loads(line, object_pairs_hook=_unique) for line in stream)
            report = analyze(rows, record, from_tick=args.from_tick, until_tick=args.until_tick,
                             resource=args.resource)
    except (OSError, ValueError, RecursionError):
        print("Cannot verify referee trace, summary or interval.", file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
