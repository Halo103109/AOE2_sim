"""Audit the referee's per-missile trace. Damage here is proposed, before HP capping."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from math import fsum, isfinite

OUTCOMES = ("primary_hit", "stray_hit", "indirect_only", "miss", "unresolved")


def _int(value):
    if type(value) is int and value >= 0:
        return value


def _num(value):
    if type(value) in (int, float):
        try:
            if isfinite(value) and value >= 0:
                return float(value)
        except OverflowError:
            pass


def _splash(raw):
    if not isinstance(raw, (list, tuple)):
        return None
    amounts = []
    for contact in raw:
        if not isinstance(contact, (list, tuple)) or len(contact) != 2:
            return None
        amount = _num(contact[1])
        if _int(contact[0]) is None or amount is None:
            return None
        amounts.append(amount)
    return len(amounts), fsum(amounts)


def _avg(values):
    return fsum(values) / len(values) if values else None


def _summarize(records):
    outcomes = dict.fromkeys(OUTCOMES, 0)
    table = {key: outcomes.copy() for key in ("accurate", "inaccurate", "unknown")}
    spill = dict.fromkeys(("impact_events", "direct_contacts", "extra_direct_contacts",
                           "stray_contacts", "multi_hit_missiles", "splash_hits",
                           "missiles_with_splash"), 0)
    actual, nominal, delta, due = [], [], [], []
    for r in records:
        group = {None: "unknown", True: "accurate", False: "inaccurate"}[r["accurate"]]
        outcomes[r["outcome"]] += 1
        table[group][r["outcome"]] += 1
        spill["impact_events"] += r["impact_events"]
        spill["direct_contacts"] += r["direct_hits"]
        spill["extra_direct_contacts"] += max(0, r["direct_hits"] - 1)
        spill["stray_contacts"] += r["stray_hits"]
        spill["multi_hit_missiles"] += int(r["direct_hits"] > 1)
        spill["splash_hits"] += r["splash_hits"]
        spill["missiles_with_splash"] += int(r["splash_hits"] > 0)
        if r["first_contact_flight"] is not None:
            actual.append(r["first_contact_flight"])
            if r["nominal_duration"] is not None:
                nominal.append(r["nominal_duration"])
                delta.append(r["delta_vs_nominal"])
            if r["delta_vs_due"] is not None:
                due.append(r["delta_vs_due"])
    return {
        "launched": len(records), "accurate": sum(table["accurate"].values()),
        "inaccurate": sum(table["inaccurate"].values()), "accuracy_unknown": sum(table["unknown"].values()),
        "outcomes": outcomes, "accuracy_vs_outcome": table, "spillover": spill,
        "unfinished": sum(r["unfinished"] for r in records),
        "incomplete": sum(r["incomplete"] for r in records),
        "timing": {"first_contacts": len(actual), "mean_actual_flight": _avg(actual),
                   "mean_nominal_duration": _avg(nominal), "mean_delta_vs_nominal": _avg(delta),
                   "mean_delta_vs_due": _avg(due), "min_actual_flight": min(actual, default=None),
                   "max_actual_flight": max(actual, default=None)},
    }


def _record(mid, launch, impacts, ends, duplicate):
    issues = {"duplicate_launch"} if duplicate else set()
    owner, intended = _int(launch.get("owner")), _int(launch.get("target"))
    mode = launch.get("mode")
    accurate = launch.get("accurate")
    if owner is None:
        issues.add("missing_owner")
    if intended is None:
        issues.add("missing_intended")
    if mode not in ("line", "ground", "pierce"):
        issues.add("invalid_mode")
        mode = None
    if type(accurate) is not bool:
        issues.add("missing_accurate")
        accurate = None
    start = _int(launch.get("tick"))
    due = _int(launch.get("impact"))
    duration = _num(launch.get("duration"))
    if None in (start, due, duration):
        issues.add("missing_timing")
    if due is not None and start is not None and due <= start:
        issues.add("invalid_timing")
        due = None

    direct, area, contacts = [], [], []
    targets = set()
    primary = stray = splash = 0
    if not impacts:
        issues.add("missing_impact")
    if mode != "pierce" and len(impacts) > 1:
        issues.add("duplicate_impact")
    for event in impacts:
        if _int(event.get("owner")) != owner:
            issues.add("owner_mismatch")
        if _int(event.get("intended")) != intended:
            issues.add("intended_mismatch")
        damage = _num(event.get("damage"))
        if damage is None:
            issues.add("missing_damage")
        else:
            direct.append(damage)
        extras = _splash(event.get("splash"))
        count = 0
        if extras is None:
            issues.add("missing_splash")
        else:
            count, amount = extras
            area.append(amount)
            splash += count

        target = _int(event.get("target"))
        if target is not None:
            if target in targets:
                issues.add("duplicate_impact")
            targets.add(target)
            primary += int(target == intended)
            stray += int(target != intended)
        expected = ("hit" if target is not None and target == intended else
                    "indirect" if target is not None or count else "miss")
        if event.get("result") != expected:
            issues.add("inconsistent_result")

        tick, fraction = _int(event.get("tick")), _num(event.get("fraction"))
        if tick is None or fraction is None:
            issues.add("missing_timing")
        elif (fraction > 1 or (start is not None and tick <= start)
              or (due is not None and tick > due)):
            issues.add("invalid_timing")
        elif target is not None or count:
            contacts.append(tick - 1 + fraction)

    # A piercing projectile can touch its primary target and keep travelling.
    # An unrelated later event does not prove that the final segment was recorded.
    if mode == "pierce":
        if not ends:
            issues.add("pierce_unclosed")
        elif (len(ends) != 1 or _int(ends[0].get("owner")) != owner
              or _int(ends[0].get("tick")) != due or _int(ends[0].get("contacts")) != len(targets)):
            issues.add("invalid_end")
    elif ends:
        issues.add("unexpected_end")

    outcome = ("unresolved" if not impacts else "primary_hit" if primary else "stray_hit" if stray
               else "indirect_only" if splash else "miss")
    first = None if {"invalid_timing", "missing_timing"} & issues else min(contacts, default=None)
    flight = first - start if first is not None else None
    return {
        "missile": mid, "owner": owner, "mode": mode, "accurate": accurate, "outcome": outcome,
        "unfinished": not impacts or "pierce_unclosed" in issues or "invalid_end" in issues,
        "incomplete": bool(issues), "issues": sorted(issues), "impact_events": len(impacts),
        "direct_hits": primary + stray, "primary_hits": primary, "stray_hits": stray, "splash_hits": splash,
        "launch_tick": start, "nominal_due_tick": due, "nominal_duration": duration,
        "nominal_tick": start + duration if start is not None and duration is not None else None,
        "first_contact_tick": first, "first_contact_flight": flight,
        "delta_vs_nominal": flight - duration if flight is not None else None,
        "delta_vs_due": first - due if first is not None else None,
        "reported_direct_damage": fsum(direct) if direct and len(direct) == len(impacts) else None,
        "reported_splash_damage": fsum(area) if area and len(area) == len(impacts) else None,
    }


def report(events: Iterable[Mapping]) -> dict:
    """Correlate launch, impact and flight_end events. Legacy shots have no such events."""
    if isinstance(events, (str, bytes, Mapping)) or not isinstance(events, Iterable):
        raise ValueError("events must be an iterable of event mappings")
    launches, impacts, ends = {}, defaultdict(list), defaultdict(list)
    duplicates = set()
    missing_ids = 0
    for event in events:
        if not isinstance(event, Mapping):
            raise ValueError("event must be a mapping")
        kind = event.get("event")
        if kind not in ("launch", "impact", "flight_end"):
            continue
        mid = event.get("missile")
        if type(mid) is not str or not mid:
            missing_ids += 1
        elif kind == "launch":
            if mid in launches:
                duplicates.add(mid)
            else:
                launches[mid] = event
        elif kind == "impact":
            impacts[mid].append(event)
        else:
            ends[mid].append(event)

    orphans = sorted(impacts.keys() - launches.keys())
    unpaired = sorted(ends.keys() - launches.keys())
    records = [_record(mid, entry, impacts[mid], ends[mid], mid in duplicates)
               for mid, entry in launches.items()]
    by_owner = defaultdict(list)
    for record in records:
        if record["owner"] is not None:
            by_owner[record["owner"]].append(record)
    incomplete = sorted(r["missile"] for r in records if r["incomplete"])
    detail = {
        "orphan_impacts": orphans, "orphan_impact_events": sum(len(impacts[k]) for k in orphans),
        "orphan_ends": unpaired, "duplicate_launches": sorted(duplicates),
        "missing_missile_events": missing_ids,
        "missing_owner_missiles": sum(r["owner"] is None for r in records),
        "unresolved_missiles": sorted(r["missile"] for r in records if r["outcome"] == "unresolved"),
        "unfinished_pierce": sorted(r["missile"] for r in records if r["mode"] == "pierce" and r["unfinished"]),
        "incomplete_missiles": incomplete,
    }
    return {"global": _summarize(records), "missiles": records, "incomplete": detail,
            "owners": {str(k): _summarize(by_owner[k]) for k in sorted(by_owner)},
            "complete": not (orphans or unpaired or missing_ids or incomplete)}
