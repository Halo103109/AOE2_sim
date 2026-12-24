"""Reconcile burst segments with the damage that really happened.

Reads only events that finished steps have recorded. ``proposed`` is the damage of
resolved hits before the HP cap, ``actual`` is what the victims lost. Nothing is
predicted. ``issues`` holds contradictions that the events prove; ``ok`` means there are
none. ``unknown`` holds what the events cannot settle, and is never counted as agreement;
``complete`` means that list is empty too.

A whole history opens with the births of tick 0. A log that opens later is a legal window:
what it lacks is unknown with the cause ``history``, what it does show is checked as usual.

    python -m sim.burst_report sim/examples/bursts.json --hz 10
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Iterable, Mapping
import json
from math import fsum, inf, isclose
from pathlib import Path

from .trajectory_report import report as trajectories

_NEAR = 1e-6
_STATES = ("in_flight", "ended", "voided", "unknown")
_GONE = ("death", "removed", "replaced_wall")
# Accepted verbs that take a worker off its previous task. Settings such as a stance,
# and requests that a unit only carries for its seat, leave a repair running.
_TASKS = frozenset(("move", "attack", "assault", "guard", "idle", "gather", "build", "renew",
                    "finish", "board", "heal", "trade", "repair", "retire"))


def _near(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=_NEAR)


class _Health:
    """HP chain of every unit, kept only as far as the events prove it.

    Building and repair raise HP without an event for each step, and research rescales it.
    Across such a gap a difference is unknown. Hits on one unit within one tick are always
    consecutive, so nothing excuses a difference between them.

    Only a birth proves the first value. Without one, the first record of HP is unknown
    before its own change, and the chain is checked from there on.
    """

    def __init__(self, issues, unknown):
        self.issues, self.unknown = issues, unknown
        self.hp, self.owner, self.struck = {}, {}, {}
        self.sites, self.repairs = set(), {}    # unfinished foundations; worker -> host
        self.gaps, self.kills, self.gone = {}, {}, set()

    def _gap(self, uid):
        if self.gaps.get(uid) == "research":    # the only one that may lower HP
            return "research"
        if uid in self.sites:
            return "construction"
        if uid in self.repairs.values():
            return "repair"
        return self.gaps.get(uid, "" if uid in self.owner else "history")

    def _reach(self, tick, uid, before, after, *, hit=False):
        """HP was ``before`` and became ``after``. Compare with the last proven value."""
        last = self.hp.get(uid)
        if last is None:
            self.unknown.append(dict(tick=tick, kind="hp", unit=uid, change=None, cause="history"))
        elif before is not None and not _near(last, before):
            cause = "" if hit and self.struck.get(uid) == tick else self._gap(uid)
            # Work only raises HP. Research may move it either way.
            if not cause or before < last and cause != "research":
                self.issues.append(f"tick {tick}: HP of {uid} does not match its damage")
            else:
                self.unknown.append(dict(tick=tick, kind="hp", unit=uid, change=before-last, cause=cause))
        self.hp[uid] = after
        self.gaps.pop(uid, None)
        if hit:
            self.struck[uid] = tick

    def read(self, event):
        kind, uid, tick = event["event"], event["actor"], event["tick"]
        if kind == "spawn":
            self.owner[uid], self.hp[uid] = event["owner"], event["hp"]
            if event["foundation"]:
                self.sites.add(uid)
        elif kind == "constructed":
            self.sites.discard(uid)
            self.gaps.setdefault(uid, "construction")
        elif kind == "accepted" and event["verb"] in _TASKS:
            self._release(uid)
            if event["verb"] == "repair":
                self.repairs[uid] = event["target"]
        elif kind == "repaired":
            self._reach(tick, uid, None, event["hp"])
            self.repairs = {k: host for k, host in self.repairs.items() if host != uid}
        elif kind == "regen":
            self._reach(tick, uid, event["hp"]-event["amount"], event["hp"])
        elif kind == "heal":
            self._reach(tick, event["target"], event["hp"]-event["amount"], event["hp"])
        elif kind == "researched":
            for unit in self.hp:
                if self.owner.get(unit, event["owner"]) == event["owner"]:
                    self.gaps[unit] = "research"
        elif kind == "damage":
            self._damage(event)
        elif kind in _GONE:
            self._release(uid)
            self.gone.add(uid)
            killer = self.kills.pop(uid, None)
            if killer and kind == "death" and event["reason"] == "combat" and killer != (tick, event["source"]):
                self.issues.append(f"tick {tick}: death of {uid} is credited to the wrong hit")

    def _release(self, worker):
        host = self.repairs.pop(worker, None)
        if host is not None:
            self.gaps.setdefault(host, "repair")

    def _damage(self, event):
        tick, uid, hurt, over, hp = (event[k] for k in ("tick", "target", "damage", "overkill", "hp"))
        self._reach(tick, uid, hp+hurt, hp, hit=True)
        if uid in self.gone:
            self.issues.append(f"tick {tick}: {uid} was hit after it had left")
        if hurt < 0 or over < 0 or hp < 0 or over and hp:
            self.issues.append(f"tick {tick}: impossible damage to {uid}")
        if hurt and hp == 0:
            self.kills[uid] = tick, event["actor"]

    def finish(self):
        self.issues += [f"tick {tick}: {uid} was killed but never died" for uid, (tick, _) in self.kills.items()]


class _History:
    """Which bursts may have begun before the log opens.

    Such a burst can only belong to an attacker without a birth in the log, and to a time
    before its first announced burst. Bursts never overlap, so at most one of them can still
    act; older ones can only have shots landing. Everything else is a contradiction.
    """

    def __init__(self, unknown):
        self.unknown = unknown
        self.opening = None                 # tick of the first event, if earlier ones may be missing
        self.owner, self.fallen = {}, {}    # unit -> seat; seat -> tick of its defeat
        self.born, self.first = set(), {}   # attacker -> number of its first announced burst
        self.older, self.plan = defaultdict(set), {}    # plan: attacker -> [number, first index, next index]

    def open(self, event):
        if event is None or event["event"] != "spawn" or event["tick"]:
            self.opening = event and event["tick"]
            self.unknown.append(dict(tick=self.opening, kind="window", cause="history"))

    def read(self, event):
        kind = event["event"]
        if kind == "spawn":
            self.born.add(event["actor"])
        if kind in ("spawn", "accepted", "launch"):
            self.owner.setdefault(event["actor"], event["owner"])
        elif kind == "defeated":
            self.fallen.setdefault(event["owner"], event["tick"])

    def admits(self, uid, number, acts):
        """May this unannounced burst predate the log? ``acts``: its plan did something now."""
        if not self.opening or uid in self.born or number >= self.first.get(uid, inf):
            return False
        if uid in self.plan:
            allowed = number == self.plan[uid][0] or not acts and number < self.plan[uid][0]
        else:
            allowed = not acts or uid not in self.first and number >= max(self.older[uid], default=number)
        if allowed:
            self.older[uid].add(number)
        return allowed

    def advance(self, uid, number, index, after):
        """The plan went from segment ``index`` to ``after``. False: it skipped or repeated one."""
        plan = self.plan.setdefault(uid, [number, index, index])
        expected, plan[2] = plan[2], after
        return expected == index

    def begin(self, uid, number):
        """A newly announced burst. False: an older one is recorded with a later number."""
        self.first.setdefault(uid, number)
        return all(old < number for old in self.older.get(uid, ()))

    def outlived(self, uid, end):
        """Did a plan that ended at tick ``end`` (None: never) go on after its seat was out?"""
        fallen = self.fallen.get(self.owner.get(uid))
        return fallen is not None and (end is None or end > fallen)


class _Shots:
    """Where every released shot is: still flying, ended, voided, or not provable.

    Moving missiles have an identity from launch to their recorded end, so a piercing one
    can have hit and still fly. Older shots have none: a segment's shots all resolve in the
    arrival tick of its ``fire`` event, each as one direct hit or one miss.
    """

    def __init__(self, issues, unknown):
        self.issues, self.unknown = issues, unknown
        self.events, self.launches, self.missed = [], defaultdict(dict), set()
        self.contacts, self.damages = defaultdict(list), defaultdict(list)
        self.landed, self.named = defaultdict(set), set()   # resolution ticks; segments with missile ids
        self.leaving, self.voids = defaultdict(set), []

    def read(self, event):
        kind = event["event"]
        if kind == "removed" or kind == "death" and event["reason"] == "resigned":
            self.leaving[event["owner"]].add(event["actor"])
        elif kind in ("cleared", "resigned"):
            # Endgame clearing drops a seat's shots, and those aimed at what it removed.
            self.voids.append((event["tick"], event["owner"], self.leaving.pop(event["owner"], set())))
        if "burst" not in event:
            return
        key = event["actor"], event["burst"], event["segment"] if "segment" in event else None
        if kind == "damage":
            self.damages[(*key, event["tick"], event["target"], event.get("splash", False))].append(
                event["damage"]+event["overkill"])
        if kind in ("damage", "miss"):
            self.landed[key].add(event["tick"])
        if "missile" not in event:
            return
        self.named.add(key)
        self.events.append(event)
        if kind == "launch":
            self.launches[key].setdefault(event["missile"], event)
        elif kind == "miss":
            self.missed.add(event["missile"])
        elif kind == "impact":
            hits = [(event["target"], False, event["damage"])] if event["target"] is not None else []
            for target, splash, amount in hits + [(t, True, amount) for t, amount in event["splash"]]:
                self.contacts[(*key, event["tick"], target, splash)].append(amount)

    def _voided(self, tick, owner, target):
        """None: the shooter's seat is not in the events, so a clearing may have hit its shots."""
        later = [(seat, gone) for at, seat, gone in self.voids if at >= tick]
        if any(owner == seat or target in gone for seat, gone in later):
            return True
        return None if later and owner is None else False

    def _flight(self, launch, record, last):
        mid = launch["missile"]
        lost = [x for x in record["issues"] if x.startswith("missing_") and x != "missing_impact"]
        wrong = [x for x in record["issues"] if not x.startswith("missing_") and x != "pierce_unclosed"]
        self.issues += [f"missile {mid}: {name}" for name in wrong]
        self.unknown += [dict(tick=launch["tick"], kind="missile", missile=mid, cause=name) for name in lost]
        if not record["unfinished"]:
            if (mid in self.missed) == bool(record["primary_hits"]):
                self.issues.append(f"missile {mid}: its hit or miss contradicts its impacts")
            return "ended"
        voided = self._voided(launch["tick"], launch.get("owner"), launch["target"])
        if voided or voided is None:
            return "voided" if voided else "unknown"
        return "in_flight" if launch["impact"] > last and not wrong else "unknown"

    def finish(self, rows, owner, last, opening):
        """``rows``: (attacker, burst, segment) -> (report row, target)."""
        audit = trajectories(self.events)
        records = {r["missile"]: r for r in audit["missiles"]}
        for name in ("orphan_impacts", "orphan_ends"):
            self.unknown += [dict(tick=None, kind="missile", missile=mid, cause="missing_launch")
                             for mid in audit["incomplete"][name]]
        for key, (row, target) in rows.items():
            if row["status"] == "earlier":      # how many shots left is not in the log
                self.unknown.append(dict(tick=None, kind="shots", unit=key[0], burst=key[1], segment=key[2],
                                         shots=None, cause="history"))
                continue
            launches = self.launches.pop(key, {})
            if row["fire_tick"] is not None and min(self.landed[key], default=inf) < row["fire_tick"]:
                self.issues.append(f"segment {row['segment']} landed before it left at tick {row['fire_tick']}")
            if row["status"] != "sent":
                if launches or row["hit"] or row["missed"] or row["other_hits"]:
                    self.issues.append(f"segment {row['segment']} due at tick {row['due_tick']} "
                                       "resolved shots that it never sent")
                continue
            for mid, launch in launches.items():
                state, record = self._flight(launch, records[mid], last), records[mid]
                contacts = record["direct_hits"]
                row["missiles"].append(dict(missile=mid, impact_tick=launch["impact"], contacts=contacts, state=state))
                row[state] += 1
                row["struck"] += contacts > 0
                if (launch["tick"], launch["target"]) != (row["fire_tick"], target):
                    self.issues.append(f"missile {mid}: launch differs from its segment")
            if launches:
                rest = row["shots"]-len(launches)
            else:
                rest = self._plain(key, row, target, owner.get(key[0]), last)
            if rest < 0:
                self.issues.append(f"segment {row['segment']} due at tick {row['due_tick']} "
                                   "resolved more shots than it sent")
            row["unknown"] += max(0, rest)
            if row["unknown"]:
                self.unknown.append(dict(tick=row["fire_tick"], kind="shots", unit=key[0], burst=key[1],
                                         segment=key[2], shots=row["unknown"], cause="no_recorded_end"))
        self.issues += [f"launch of unannounced segment {key}" for key in self.launches]
        self._amounts(opening)

    def _plain(self, key, row, target, owner, last):
        """Shots without an identity. Returns how many of them the events leave open."""
        done, landed = row["hit"]+row["missed"], self.landed[key]
        if row["impact_tick"] is None and key not in self.named:
            # The log opens between this release and its announcement: its arrival tick is lost.
            row["struck"], row["ended"] = row["hit"], done
            return row["shots"]-done
        if row["impact_tick"] is None:
            return row["shots"]
        if any(tick > row["impact_tick"] for tick in landed):
            self.issues.append(f"segment {row['segment']} due at tick {row['due_tick']} landed after its arrival")
        if key in self.named or landed and min(landed) < row["impact_tick"]:
            # Moving missiles whose launches are not in the events. A hit need not end one.
            return row["shots"]
        row["struck"], row["ended"] = row["hit"], done
        rest = row["shots"]-done
        voided = rest > 0 and self._voided(row["fire_tick"], owner, target)
        state = "voided" if voided else "in_flight" if row["impact_tick"] > last and voided is False else ""
        if rest <= 0 or row["ended"] or not state:
            return rest
        row[state] = rest
        return 0

    def _amounts(self, opening):
        """Each recorded contact must appear once, with its own amount, among the damage."""
        flown = {key[:3] for key in self.contacts}
        for key in self.contacts.keys() | {k for k in self.damages if k[:3] in flown}:
            contacts, damages = sorted(self.contacts.get(key, ())), sorted(self.damages.get(key, ()))
            if opening and key[3] == opening and len(contacts) < len(damages):
                # The log opens amid the impacts of this tick. Those it holds still need their damage.
                rest = list(damages)
                for amount in contacts:
                    match = next((i for i, value in enumerate(rest) if _near(amount, value)), None)
                    if match is not None:
                        del rest[match]
                if len(rest) == len(damages)-len(contacts):
                    self.unknown.append(dict(tick=opening, kind="impact", unit=key[4], cause="history"))
                    continue
            if len(contacts) != len(damages) or not all(map(_near, contacts, damages)):
                self.issues.append(f"tick {key[3]}: damage to {key[4]} by {key[0]} differs from its impacts")


def _burst(actor, number, *, weapon=None, target=None, interrupt=None, segments=(), announced=True):
    """``announced=False``: it began before the log, so only the segments that it shows are listed."""
    return dict(actor=actor, burst=number, announced=announced, weapon=weapon, target=target, interrupt=interrupt,
                end=None, end_tick=None, upgrades=[], segments=list(segments))


def _segment(index, due, shots):
    return dict(segment=index, due_tick=due, shots=shots, status="pending", fire_tick=None, impact_tick=None,
                hit=0, missed=0, struck=0, **dict.fromkeys(_STATES, 0), other_hits=0, proposed=[], actual=[],
                overkill=[], kills=0, missiles=[])


def report(events: Iterable[Mapping], *, tick: int | None = None) -> dict:
    """Per-segment ledger, proven contradictions, and everything the events leave open.

    ``tick`` is the last finished step that the events cover, by default that of the last
    event. Pass World.tick when the match has moved on in silence.
    """
    if isinstance(events, (str, bytes, Mapping)) or not isinstance(events, Iterable):
        raise ValueError("events must be an iterable of event mappings")
    bursts, fires, issues, unknown = {}, {}, [], []
    health, shots, history = _Health(issues, unknown), _Shots(issues, unknown), _History(unknown)
    last, outcome, contacts, count = -1, None, [], -1

    def find(event, *, acts=False):
        """The burst of this event, or None. One that began before the log is entered here."""
        key = event["actor"], event["burst"]
        if key in bursts and bursts[key]["announced"]:
            return bursts[key]
        if not history.admits(*key, acts):
            return None
        return bursts.setdefault(key, _burst(*key, announced=False))

    def aimed(burst, target, tick):
        """Learn the target of a burst whose announcement is missing. It can never change."""
        if burst["target"] is None:
            burst["target"] = target
        elif burst["target"] != target:
            issues.append(f"tick {tick}: burst {burst['burst']} of {burst['actor']} changed its target")

    def acted(burst, event, index, after):
        """Progress of a plan whose earlier part is missing."""
        aimed(burst, event["target"], event["tick"])
        if burst["end"] or not history.advance(burst["actor"], burst["burst"], index, after):
            issues.append(f"tick {event['tick']}: burst {burst['burst']} of {burst['actor']} is out of sequence")

    def segment(event, *, acts=False):
        burst, index = find(event, acts=acts), event["segment"]
        if burst is None or burst["announced"] and index >= len(burst["segments"]):
            issues.append(f"tick {event['tick']}: {event['event']} of unknown segment "
                          f"{(event['actor'], event['burst'], index)}")
            return None, None
        if burst["announced"]:
            return burst, burst["segments"][index]
        if acts:
            acted(burst, event, index, index+1)
        row = next((r for r in burst["segments"] if r["segment"] == index), None)
        if row is None:
            row = _segment(index, None, None)
            row["status"] = "earlier"
            burst["segments"].append(row)
        return burst, row

    def sent(event):
        burst, row = segment(event, acts=True)
        if row is None:
            return
        if not burst["announced"]:
            row.update(status="sent", shots=event["shots"], fire_tick=event["tick"], impact_tick=event["impact"])
            return
        if row["status"] != "pending":
            issues.append(f"tick {event['tick']}: segment {event['segment']} left twice")
        if (event["tick"], event["shots"], event["target"]) != (row["due_tick"], row["shots"], burst["target"]):
            issues.append(f"tick {event['tick']}: segment {event['segment']} differs from its plan")
        row.update(status="sent", fire_tick=event["tick"], impact_tick=event["impact"])

    for count, event in enumerate(events):
        kind, uid = event["event"], event["actor"]
        if not count:
            history.open(event)
        if event["tick"] < last:
            issues.append(f"tick {event['tick']}: {kind} is out of order")
        last = max(last, event["tick"])
        health.read(event)
        shots.read(event)
        history.read(event)
        if kind == "ended":
            outcome = dict(tick=event["tick"], status=event["status"])
        elif kind == "burst":
            key = uid, event["burst"]
            if key in bursts:
                issues.append(f"tick {event['tick']}: burst {key} began twice")
            if not history.begin(*key):
                issues.append(f"tick {event['tick']}: burst {key} began after a later one")
            bursts[key] = _burst(*key, weapon=event["weapon"], target=event["target"], interrupt=event["interrupt"],
                                 segments=[_segment(i, *row) for i, row in
                                           enumerate(zip(event["due"], event["shots"]))])
            # The first segment is fired just before its burst is announced.
            if key in fires:
                sent(fires.pop(key))
            elif not count and history.opening:     # the log opens exactly between the two
                bursts[key]["segments"][0].update(status="sent", fire_tick=event["tick"])
        elif kind == "fire" and "burst" in event:
            key = uid, event["burst"]
            if event["segment"] == 0 and key not in bursts:
                fires[key] = event
            else:
                sent(event)
        elif kind == "burst_skip":
            burst, row = segment(event, acts=True)
            if row is not None:
                row["status"] = "forfeited: " + event["reason"]
                if not burst["announced"]:
                    row["shots"] = event["shots"]
        elif kind in ("burst_upgrade", "burst_end"):
            burst = find(event, acts=True)
            if burst is None or burst["end"]:
                issues.append(f"tick {event['tick']}: unexpected {kind} of burst {event['burst']}")
                continue
            if not burst["announced"]:
                index = event["next"] if kind == "burst_upgrade" else event["sent"]+event["forfeited"]
                acted(burst, event, index, index)
            if kind == "burst_upgrade":
                burst["upgrades"].append(dict(tick=event["tick"], item=event["item"], kind=event["kind_name"],
                                              next=event["next"]))
                continue
            burst.update(end=event["reason"], end_tick=event["tick"])
            for row in burst["segments"]:
                if row["status"] == "pending":
                    row["status"] = "cancelled"
            states = [row["status"].partition(":")[0] for row in burst["segments"]]
            # Without the announcement only a lower bound of what left or lapsed is known.
            if (any(states.count(name) != event[name] for name in ("sent", "forfeited", "cancelled"))
                    if burst["announced"] else
                    states.count("sent")+states.count("earlier") > event["sent"]
                    or states.count("forfeited") > event["forfeited"]):
                issues.append(f"tick {event['tick']}: burst {event['burst']} miscounts its segments")
        elif kind == "miss" and "burst" in event:
            burst, row = segment(event)
            if row is not None:
                row["missed"] += 1
                if not burst["announced"]:
                    aimed(burst, event["target"], event["tick"])
        elif kind == "impact" and "burst" in event:
            burst = find(event)
            if burst is not None and not burst["announced"]:
                aimed(burst, event["intended"], event["tick"])
        elif kind == "damage" and "burst" in event:
            burst, row = segment(event)
            if row is None:
                continue
            if not burst["announced"] and "splash" not in event:    # neither missiles nor areas exist
                aimed(burst, event["target"], event["tick"])
            contacts.append((burst, row, event))
            row["proposed"].append(event["damage"]+event["overkill"])
            row["actual"].append(event["damage"])
            row["overkill"].append(event["overkill"])
            row["kills"] += bool(event["damage"] and event["hp"] == 0)

    last = last if tick is None else max(last, tick)
    if count < 0 < last:        # steps without a single event, such as an untraced match
        history.open(None)
    issues += [f"fire of unannounced burst {key}" for key in fires]
    health.finish()
    for burst, row, event in contacts:      # now that every target the log can tell is known
        direct = event["target"] == burst["target"] and not event.get("splash", False)
        row["hit" if direct else "other_hits"] += 1
    for key, burst in bursts.items():
        if burst["announced"]:
            continue
        unknown.append(dict(tick=None, kind="burst", unit=key[0], burst=key[1], cause="history"))
        burst["segments"].sort(key=lambda row: row["segment"])
        number, start, _ = history.plan.get(key[0], (None, None, None))
        for row in burst["segments"]:
            if number == key[1] and row["status"] == "earlier" and row["segment"] >= start:
                row["status"] = "unsent"    # the log covers its turn, and it did not leave
        if number != key[1]:
            burst["end"] = "unknown"        # only its shots appear, so its plan may be long over
        elif not burst["end"] and key[0] in history.first:
            issues.append(f"burst {key[1]} of {key[0]} never ended before the next one")
    unknown += [dict(tick=None, kind="unit", unit=uid, cause="history")
                for uid in dict.fromkeys(uid for uid, _ in bursts) if uid not in history.born]
    shots.finish({(*key, row["segment"]): (row, burst["target"]) for key, burst in bursts.items()
                  for row in burst["segments"]}, health.owner, last, history.opening)
    for burst in bursts.values():
        if burst["end"] != "unknown" and history.outlived(burst["actor"], burst["end_tick"]):
            issues.append(f"burst {burst['burst']} of {burst['actor']} outlived the defeat of its seat")
        if burst["end"]:
            continue
        # A time cut leaves a plan open, a result does not. Every due segment left a record.
        if outcome and outcome["status"] != "timeout":
            issues.append(f"burst {burst['burst']} of {burst['actor']} outlived a decided match")
        issues += [f"segment {row['segment']} due at tick {row['due_tick']} was neither sent nor skipped"
                   for row in burst["segments"] if row["status"] == "pending" and row["due_tick"] <= last]
    rows = [row for burst in bursts.values() for row in burst["segments"]]
    for row in rows:
        for name in ("proposed", "actual", "overkill"):
            row[name] = fsum(row[name])
    totals = {name: fsum(row[name] for row in rows) for name in ("proposed", "actual", "overkill")}
    totals.update({name: sum(row[name] for row in rows)
                   for name in ("hit", "missed", "struck", *_STATES, "other_hits", "kills")})
    totals.update(bursts=len(bursts), open=sum(b["end"] is None for b in bursts.values()),
                  pending=sum(row["status"] == "pending" for row in rows),
                  shots=sum(row["shots"] for row in rows if row["status"] == "sent"))
    return dict(ok=not issues, complete=not unknown, issues=issues, unknown=unknown, tick=last, outcome=outcome,
                totals=totals, bursts=list(bursts.values()))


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
    result = report(world.events, tick=world.tick)
    result.update(hz=world.hz, checksum=world.checksum(),
                  units=[dict(id=u.id, owner=u.owner, kind=u.kind, hp=u.hp) for u in world.units.values()])
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
