"""Per-missile trajectory audit from World event traces (stdlib only)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from math import fsum, isfinite

OUTCOMES = ("primary_hit", "stray_hit", "indirect_only", "miss", "unresolved")


def _int(v): return v if type(v) is int else None
def _num(v): return float(v) if type(v) in (int, float) and isfinite(v) else None
def _owner(v): return v if type(v) is int or (type(v) is str and v) else None
def _mid(v): return v if type(v) is str and v else None


def _splash(raw):
    if not isinstance(raw, (list, tuple)): return None
    dmgs = [_num(x[1]) for x in raw if isinstance(x, (list, tuple)) and len(x) == 2]
    return None if len(dmgs) != len(raw) or any(d is None or d < 0 for d in dmgs) else (len(raw), fsum(dmgs))


def _summarize(recs):
    outcomes = {k: 0 for k in OUTCOMES}
    by_acc = {k: {o: 0 for o in OUTCOMES} for k in ("accurate", "inaccurate", "unknown")}
    acc = {"accurate": 0, "inaccurate": 0, "unknown": 0}
    sp = dict.fromkeys(("impact_events", "direct_contacts", "extra_direct_contacts",
                        "stray_contacts", "multi_hit_missiles", "splash_hits", "missiles_with_splash"), 0)
    unfinished = incomplete = 0
    actuals, noms, d_nom, d_due = [], [], [], []
    for r in recs:
        ak = "accurate" if r["accurate"] is True else "inaccurate" if r["accurate"] is False else "unknown"
        acc[ak] += 1; outcomes[r["outcome"]] += 1; by_acc[ak][r["outcome"]] += 1
        sp["impact_events"] += r["impact_events"]; sp["direct_contacts"] += r["direct_hits"]
        sp["extra_direct_contacts"] += max(0, r["direct_hits"] - 1); sp["stray_contacts"] += r["stray_hits"]
        sp["multi_hit_missiles"] += int(r["direct_hits"] > 1)
        sp["splash_hits"] += r["splash_hits"]; sp["missiles_with_splash"] += int(r["splash_hits"] > 0)
        unfinished += int(r["unfinished"]); incomplete += int(r["incomplete"])
        if r["first_contact_flight"] is not None:
            actuals.append(r["first_contact_flight"])
            if r["nominal_duration"] is not None: noms.append(r["nominal_duration"]); d_nom.append(r["delta_vs_nominal"])
            if r["delta_vs_due"] is not None: d_due.append(r["delta_vs_due"])
    avg = lambda xs: (fsum(xs) / len(xs)) if xs else None
    return {"launched": len(recs), "accurate": acc["accurate"], "inaccurate": acc["inaccurate"],
            "accuracy_unknown": acc["unknown"], "outcomes": outcomes, "accuracy_vs_outcome": by_acc,
            "spillover": sp, "unfinished": unfinished, "incomplete": incomplete,
            "timing": {"first_contacts": len(actuals), "mean_actual_flight": avg(actuals),
                       "mean_nominal_duration": avg(noms), "mean_delta_vs_nominal": avg(d_nom),
                       "mean_delta_vs_due": avg(d_due), "min_actual_flight": min(actuals) if actuals else None,
                       "max_actual_flight": max(actuals) if actuals else None}}


def _build_record(mid, l_ev, evs, dup, has_miss, max_tick):
    issues = ["duplicate_launch"] if dup else []
    owner = _owner(l_ev.get("owner"))
    if owner is None: issues.append("missing_owner")
    mode = l_ev.get("mode") if type(l_ev.get("mode")) is str else None
    acc = l_ev.get("accurate") if type(l_ev.get("accurate")) is bool else None
    if acc is None: issues.append("missing_accurate")
    l_tick, due, nom_dur = _int(l_ev.get("tick")), _int(l_ev.get("impact")), _num(l_ev.get("duration"))
    if nom_dur is not None and nom_dur < 0: nom_dur = None; issues.append("invalid_timing")
    elif l_tick is None or nom_dur is None: issues.append("missing_timing")
    if due is not None and l_tick is not None and due < l_tick: due = None; issues.append("invalid_timing")
    l_target, p_hits, s_hits, splash_hits, has_ind, bad_time, first_c = l_ev.get("target"), 0, 0, 0, False, False, None
    dir_dmg, spl_dmg = (0.0, 0.0) if evs else (None, None)
    for ie in evs:
        io = _owner(ie.get("owner"))
        if owner is not None and io is not None and io != owner: issues.append("owner_mismatch")
        intended = ie.get("intended") if "intended" in ie else l_target
        if "intended" in ie and l_target is not None and ie.get("intended") != l_target: issues.append("intended_mismatch")
        target, res = ie.get("target"), ie.get("result")
        sp = _splash(ie.get("splash")) if "splash" in ie else None
        if sp is None: issues.append("missing_splash"); spl_dmg = None; sp_cnt = 0
        else: sp_cnt = sp[0]; splash_hits += sp_cnt; spl_dmg = None if spl_dmg is None else spl_dmg + sp[1]
        dmg = _num(ie.get("damage")) if "damage" in ie else None
        if dmg is None or dmg < 0: issues.append("missing_damage"); dir_dmg = None
        elif dir_dmg is not None: dir_dmg += dmg
        is_c = target is not None or sp_cnt > 0 or res in ("hit", "indirect")
        if target is not None:
            is_p = (res == "hit") if intended is None else (target == intended)
            if intended is None: issues.append("missing_intended")
            p_hits += int(is_p); s_hits += int(not is_p)
            if res == "miss": issues.append("inconsistent_result")
        else:
            if res == "hit": issues.append("inconsistent_result")
            has_ind = has_ind or sp_cnt > 0 or res == "indirect"
        it, frac = _int(ie.get("tick")), _num(ie.get("fraction"))
        if it is None or frac is None: issues.append("missing_timing"); bad_time = bad_time or is_c
        elif not (0.0 <= frac <= 1.0) or (l_tick is not None and (it - 1 + frac) < l_tick - 1e-12):
            issues.append("invalid_timing"); bad_time = bad_time or is_c
        elif is_c:
            at = (it - 1) + frac
            if first_c is None or at < first_c: first_c = at
    if bad_time: first_c = None
    outcome = ("unresolved" if not evs else "primary_hit" if p_hits else "stray_hit" if s_hits
               else "indirect_only" if has_ind else "miss")
    if not evs: issues.append("missing_impact")
    p_open = bool(evs and mode == "pierce" and not has_miss and (due is None or max_tick is None or max_tick < due))
    if p_open: issues.append("pierce_unclosed")
    uniq = sorted(set(issues))
    flight = (first_c - l_tick) if (first_c is not None and l_tick is not None) else None
    return {"missile": mid, "owner": owner, "mode": mode, "accurate": acc, "outcome": outcome,
            "unfinished": outcome == "unresolved" or p_open, "incomplete": bool(uniq), "issues": uniq,
            "impact_events": len(evs), "direct_hits": p_hits + s_hits, "primary_hits": p_hits,
            "stray_hits": s_hits, "splash_hits": splash_hits, "launch_tick": l_tick, "nominal_due_tick": due,
            "nominal_duration": nom_dur,
            "nominal_tick": (l_tick + nom_dur) if (l_tick is not None and nom_dur is not None) else None,
            "first_contact_tick": first_c, "first_contact_flight": flight,
            "delta_vs_nominal": (flight - nom_dur) if (flight is not None and nom_dur is not None) else None,
            "delta_vs_due": (first_c - due) if (first_c is not None and due is not None) else None,
            "reported_direct_damage": dir_dmg, "reported_splash_damage": spl_dmg}, p_open


def report(events: Iterable[Mapping]) -> dict:
    """Correlate launch/impact events per missile without inferring unseen damage."""
    if isinstance(events, (str, bytes, Mapping)) or not isinstance(events, Iterable):
        raise ValueError("events must be an iterable of event mappings")
    launches, impacts, missed, dups, missing_mid, max_tick = {}, {}, set(), set(), 0, None
    for ev in events:
        if not isinstance(ev, Mapping): raise ValueError(f"event must be a mapping, got {type(ev).__name__}")
        t = _int(ev.get("tick"))
        if t is not None and (max_tick is None or t > max_tick): max_tick = t
        kind = ev.get("event")
        if kind not in ("launch", "impact", "miss"): continue
        mid = _mid(ev.get("missile"))
        if mid is None: missing_mid += int(kind != "miss"); continue
        if kind == "launch":
            if mid in launches: dups.add(mid)
            else: launches[mid] = ev
        elif kind == "impact": impacts.setdefault(mid, []).append(ev)
        else: missed.add(mid)
    orphans = sorted(k for k in impacts if k not in launches)
    recs, by_owner, unresolved, p_open_ids, inc_ids, missing_owner = [], {}, [], [], [], 0
    for mid, l_ev in launches.items():
        rec, p_open = _build_record(mid, l_ev, impacts.get(mid, ()), mid in dups, mid in missed, max_tick)
        recs.append(rec)
        if rec["owner"] is None: missing_owner += 1
        else: by_owner.setdefault(rec["owner"], []).append(rec)
        if rec["outcome"] == "unresolved": unresolved.append(mid)
        if p_open: p_open_ids.append(mid)
        if rec["incomplete"]: inc_ids.append(mid)
    owners = {str(k): _summarize(by_owner[k])
              for k in sorted(by_owner, key=lambda k: (0, k, "") if type(k) is int else (1, 0, str(k)))}
    inc = {"orphan_impacts": orphans, "orphan_impact_events": sum(len(impacts[k]) for k in orphans),
           "duplicate_launches": sorted(dups), "missing_missile_events": missing_mid,
           "missing_owner_missiles": missing_owner, "unresolved_missiles": sorted(unresolved),
           "unfinished_pierce": sorted(p_open_ids), "incomplete_missiles": sorted(inc_ids)}
    return {"global": _summarize(recs), "owners": owners, "missiles": recs,
            "incomplete": inc, "complete": not (orphans or dups or missing_mid or inc_ids)}
