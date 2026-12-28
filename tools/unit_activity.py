"""Count distinct actors, movement settings and actual firing in a full referee trace.

Run offline as python -m tools.unit_activity EVENTS SUMMARY. No policy or engine hooks.
Group by the owner and unit type at spawn, even for shots arriving after a loss.
"""
import argparse
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
import json
import math
from pathlib import Path
import sys

from sim.rules import digest


def _number(n, minimum=None):
    if type(n) is not int or minimum is not None and n < minimum:
        raise ValueError("invalid trace integer")
    return n


def _name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("event name or type missing")
    return value


def _reference(record):
    """Recognize a complete worker observation or the local zero-origin referee export."""
    if (not isinstance(record, dict) or record.get("training_eligible") is not False
            or record.get("role", "referee") != "referee"):
        raise ValueError("expected a diagnostic summary")
    if record.get("schema") == "sim.research.worker_windows.v1":
        if (record.get("role") != "referee" or _number(record.get("from_tick")) != 0
                or record.get("status") not in ("win", "draw", "timeout", "observation_limit")):
            raise ValueError("expected a full observation")
        ledger = record.get("reconciliation")
        count, signature = record.get("event_count"), record.get("events")
    elif "schema" not in record and record.get("calibrated") is False and "from_tick" not in record:
        ledger = record.get("ledger")
        count, signature = record.get("events"), record.get("order_hash")
    else:
        raise ValueError("unknown observation format")
    if not isinstance(ledger, dict) or ledger.get("ok") is not True or ledger.get("state_ok") is not True:
        raise ValueError("unreconciled observation")
    if not isinstance(signature, str) or len(signature) != 64:
        raise ValueError("missing ordered digest")
    return _number(record.get("tick"), 0), _number(count, 1), signature


@dataclass
class _Activity:
    orders: Counter = field(default_factory=Counter)
    settings: Counter = field(default_factory=Counter)
    movers: set = field(default_factory=set)
    fired: set = field(default_factory=set)
    after_move: set = field(default_factory=set)
    dealt: set = field(default_factory=set)
    fires: int = 0
    hits: int = 0
    amount: float = 0

    def report(self):
        return dict(orders=dict(self.orders), move_same_tick_stance=dict(self.settings),
                    movers=len(self.movers), movers_also_firing=len(self.movers & self.fired),
                    movers_firing_later=len(self.after_move),
                    firing_units=len(self.fired), fire_events=self.fires,
                    damaging_units=len(self.dealt), positive_damage_events=self.hits, damage=self.amount)


def analyze(events, record, *, from_tick=0, until_tick=None):
    """Verify the whole input. All activity, including first moves, is window-local."""
    last, expected_count, expected_hash = _reference(record)
    stop = last + 1 if until_tick is None else _number(until_tick)
    if not _number(from_tick, 0) < stop <= last + 1:
        raise ValueError("invalid half-open interval")
    units, groups = {}, {}
    moves, stances = {}, {}
    nonunit = Counter()
    fingerprint = sha256()
    previous = count = 0

    def flush():
        # A stance setting is independent of a move and can occur later in the same tick.
        for uid, group in moves.items():
            group.settings[str(stances.get(uid, "unobserved"))] += 1
        moves.clear()
        stances.clear()

    for count, row in enumerate(events, 1):
        if not isinstance(row, dict):
            raise ValueError("invalid event")
        tick = _number(row.get("tick"), previous)
        if tick > last or count > expected_count or count == 1 and tick:
            raise ValueError("trace bounds")
        if tick != previous:
            flush()
        previous = tick
        fingerprint.update(bytes.fromhex(digest(row)))
        name = _name(row.get("event"))
        uid = _number(row.get("actor"))
        if name == "spawn":
            if uid <= 0 or uid in units:
                raise ValueError("invalid spawn")
            units[uid] = _number(row.get("owner"), 1), _name(row.get("kind_name"))
            continue
        if name not in ("accepted", "stance", "fire", "damage"):
            continue
        inside = from_tick <= tick < stop
        if uid <= 0:
            # In particular, a negative animal handle is never a soldier.
            if inside:
                nonunit[name] += 1
            continue
        if uid not in units:
            raise ValueError("missing actor spawn")
        key = units[uid]
        if name == "accepted" and (_number(row.get("owner"), 1) != key[0] or row.get("reason", "") != ""):
            raise ValueError("wrong order owner or rejected order")
        if not inside:
            continue
        if name == "stance":
            value = _number(row.get("stance"), 0)
            if value > 3 or uid in stances:
                raise ValueError("invalid or ambiguous stance")
            stances[uid] = value
            continue
        if name == "accepted" and row.get("verb") == "stance":
            continue
        if key not in groups:
            groups[key] = _Activity()
        group = groups[key]
        if name == "accepted":
            verb = _name(row.get("verb"))
            group.orders[verb] += 1
            if verb == "move":
                if uid in moves:
                    raise ValueError("ambiguous move")
                moves[uid] = group
                group.movers.add(uid)
        elif name == "fire":
            group.fires += 1
            group.fired.add(uid)
            if uid in group.movers:
                group.after_move.add(uid)
        else:
            amount = row.get("damage")
            if type(amount) not in (int, float) or not math.isfinite(amount) or amount < 0:
                raise ValueError("invalid damage")
            if amount > 0:
                group.hits += 1
                group.amount += amount
                if not math.isfinite(group.amount):
                    raise ValueError("invalid damage total")
                group.dealt.add(uid)
    flush()
    if count != expected_count or fingerprint.hexdigest() != expected_hash:
        raise ValueError("wrong summary or incomplete event stream")
    seats = {}
    for (owner, kind), group in sorted(groups.items()):
        seats.setdefault(str(owner), {})[kind] = group.report()
    return dict(schema="sim.research.unit_activity.v1", role="referee", training_eligible=False,
                calibrated=False, from_tick=from_tick, until_tick=stop, verified_events=count,
                nonpositive_actors=dict(nonunit), by_spawn=seats)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path, help="whole ordered event stream in JSON Lines format")
    parser.add_argument("summary", type=Path, help="matching reconciled observation or referee export")
    parser.add_argument("--from-tick", type=int, default=0)
    parser.add_argument("--until-tick", type=int, help="exclusive")
    args = parser.parse_args(argv)
    try:
        record = json.loads(args.summary.read_text(encoding="utf8"), object_pairs_hook=_unique)
        with args.events.open(encoding="utf8") as stream:
            report = analyze((json.loads(line, object_pairs_hook=_unique) for line in stream), record,
                             from_tick=args.from_tick, until_tick=args.until_tick)
        print(json.dumps(report, sort_keys=True, allow_nan=False))
    except (OSError, ValueError, OverflowError, RecursionError):
        print("Could not verify the event stream, summary or interval.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
