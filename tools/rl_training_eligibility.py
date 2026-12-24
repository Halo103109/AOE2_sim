"""Export replay-verified learning evidence with refusal reasons. Never a trainer.

Every fact is recomputed from a ``sim.session`` archive: the seat's own view at each
decision, orders, receipts, the debit the engine actually took, refunds, fork ancestry and
the ending. Model inputs and referee evidence are separate documents. Nothing here issues
labels, partitions or training permission: ``training_eligible`` is always false, and an
empty refusal list only means this side found no defect. AOE2_BOT decides and fits.
See docs/rl-training-eligibility.md.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

import sim
from sim import Order, accounting
from sim.session import Limits, ReplayError, Session
from sim.session.codec import decode, digest, document, encode, keys, read, require
from sim.session.replay import reconstruct

INPUTS, REFEREE = "sim.evidence.inputs.v1", "sim.evidence.referee.v1"
FORK, SMOKE = "sim.evidence.fork.v1", "sim.evidence.smoke.v1"
HEADS = ("policy", "value", "q")
# Verb -> the event the engine writes only after the price left the stock.
PAYMENT = {"train": "queued", "research": "queued", "build": "foundation", "renew": "reseeding"}
# Verbs known to move no resources when accepted. Any other verb stays unknown.
FREE = frozenset(("attack", "assault", "board", "cancel", "cancel_build", "cancel_job", "drop",
                  "finish", "gather", "guard", "idle", "move", "patrol", "rally", "retire",
                  "stance", "unload"))
CLOCK_REASONS = {"score", "time", "timeout"}
SETTLED_REASONS = {"conquest", "last_standing", "resign", "wonder", "objective", "wonder+objective"}
TERMINAL_CODES = {"terminal_timeout", "terminal_truncated", "terminal_unverified"}
ORIGIN = ("controller", "input", "assists", "approximations", "diagnostic")
PLAYED_HISTORY_VERSION = 2
BUILTIN_MODES = ("match", "arena", "scenario")


def engine_fingerprint():
    """Content of the installed kernel, so a submodule pin and main are told apart."""
    root = Path(sim.__file__).resolve().parent
    names = sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                   if p.suffix in (".py", ".json"))
    return digest([[n, sha256((root / n).read_bytes().replace(b"\r\n", b"\n")).hexdigest()]
                   for n in names if n.split("/")[0] not in ("tests", "examples", "__pycache__")])


# --- one archive ---

def _origins(raw, seats):
    """Who chose external commands cannot be replayed. The host has to declare it."""
    raw = {} if raw is None else raw
    require(type(raw) is dict, "origins must map seats to declarations")
    result = {}
    for seat, row in raw.items():
        require(str(seat) in {str(k) for k in seats}, "origin for an unknown seat")
        keys(row, *ORIGIN)
        require(type(row["controller"]) is str and len(row["controller"]) == 64
                and not set(row["controller"]) - set("0123456789abcdef"),
                "a controller needs a SHA-256 identity")
        require(row["input"] in ("seat-view", "referee"), "unknown controller input")
        require(type(row["diagnostic"]) is bool, "diagnostic must be explicit")
        for name in ("assists", "approximations"):
            require(type(row[name]) in (list, tuple) and all(type(v) is str for v in row[name]),
                    f"{name} must list names")
        result[str(seat)] = {k: list(row[k]) if type(row[k]) is tuple else row[k] for k in ORIGIN}
    return result


def _origin_codes(control, declared):
    if "external" not in control:
        return set()  # built-in controllers and held orders only ever receive the seat's View
    if declared is None:
        return {"origin_unknown"}
    codes = set()
    if declared["input"] != "seat-view":
        codes.add("hidden_information")
    if declared["assists"]:
        codes.add("assisted_dispatch")
    if declared["approximations"]:
        codes.add("simulation_approximate")
    if declared["diagnostic"]:
        codes.add("script_diagnostic")
    return codes


class _Jobs:
    """Follow each debit through its producer queue or building site."""

    def __init__(self):
        self.queues, self.sites = defaultdict(list), {}

    def charge(self, event, owner):
        job = dict(status="paid", event=event["event"], tick=event["tick"], cost=event["cost"],
                   refund=None, completed=None, lost=None)
        if event["event"] == "queued":
            self.queues[event["actor"]].append((owner, event["item"], job))
        else:
            self.sites[event["actor"]] = job
        return job

    def follow(self, e):
        kind, actor, tick = e["event"], e["actor"], e["tick"]
        if kind in ("trained", "interrupted", "cancelled"):
            index, queue = e.get("index", 0), self.queues[actor]
            if 0 <= index < len(queue):
                job = queue.pop(index)[2]
                if kind == "cancelled":
                    job["refund"] = dict(tick=tick, amount=e["refund"])
                else:
                    job["completed" if kind == "trained" else "lost"] = tick
        elif kind == "researched":  # this event names no producer
            heads = [q for q in self.queues.values() if q and q[0][:2] == (e["owner"], e["item"])]
            if len(heads) == 1:
                heads[0].pop(0)[2]["completed"] = tick
        elif actor in self.sites:
            if kind in ("constructed", "renewed"):
                self.sites.pop(actor)["completed"] = tick
            elif kind == "build_cancelled":
                self.sites.pop(actor)["refund"] = dict(tick=tick, amount=e["refund"])
            elif kind in ("death", "removed"):
                # Endgame's remove cleanup writes a removal rather than a
                # death. The paid, unfinished site no longer exists either way.
                self.sites.pop(actor)["lost"] = tick


def _payments(events, turns):
    """Attribute debits by the engine's own order: debit first, then its acceptance.

    ``turns`` lists (tick, {seat: orders}). A quote, a receipt or a stock difference is
    never used. Any count that does not line up leaves the payment unknown.
    """
    jobs, at = _Jobs(), defaultdict(list)
    waiting = []
    for e in events:
        if e["event"] in PAYMENT.values():
            waiting.append(e)
        elif e["event"] in ("accepted", "rejected"):
            verb, paid = e["verb"], waiting
            waiting = []
            if e["event"] == "rejected":
                row = dict(status="unknown" if paid else "not_charged")
            elif verb in PAYMENT:
                ok = (len(paid) == 1 and paid[0]["event"] == PAYMENT[verb]
                      and paid[0].get("builder", paid[0]["actor"]) == e["actor"]
                      and paid[0].get("item", e["item"]) == e["item"])
                row = jobs.charge(paid[0], e["owner"]) if ok else dict(status="unknown")
            else:
                row = dict(status="free" if verb in FREE and not paid else "unknown")
            at[e["tick"], e["owner"]].append((e["actor"], verb, row))
        else:
            jobs.follow(e)
    result = []
    for tick, batches in turns:
        seats = {}
        for seat, orders in batches.items():
            # A scenario may have issued opening orders at tick 0, before the first turn.
            found = at[tick, seat][-len(orders):] if orders else []
            same = [(a, v) for a, v, _ in found] == [(o["actor"], o["verb"]) for o in orders]
            seats[seat] = ([row for _, _, row in found] if same
                           else [dict(status="unknown") for _ in orders])
        result.append(seats)
    return result


def _plain(value):
    return decode(encode(value), Limits())


def _ending_refusal(terminal):
    status, reason = terminal["status"], terminal.get("reason")
    if status == "running":
        return "terminal_truncated"
    if status == "timeout" or reason in CLOCK_REASONS:
        return "terminal_timeout"
    if status not in ("win", "draw") or reason not in SETTLED_REASONS:
        return "terminal_unverified"  # includes old referee files with no reason
    return None


def _terminal(world, turn):
    endgame = world.systems.endgame if world.systems else None
    # Endgame keeps the actual reason even when public outcome.detail is off.
    # Without Endgame, World._settle has only elimination and plain timeout.
    if endgame is not None:
        reason = endgame.reason
    elif turn.status in ("win", "draw"):
        reason = world.victory
    else:
        reason = "timeout" if turn.status == "timeout" else None
    return dict(status=turn.status, winners=turn.winners, tick=turn.tick, reason=reason)


def _played_history(start, initial, log, engine, terminal_tick):
    """Identity of the executed recording, separate from raw ancestry.

    Session.step always records the requested cadence, even when the host
    uses its default. For the built-in constructors the top-level interval
    and Match/Arena.config.interval only choose this scheduler default;
    setup does not pass them to the world or controllers. Consequently the
    actual frames, not the unused defaults, bind the cadence. Keep ALL other
    opening settings (including native policies, seed, orientation, rules,
    book and their insertion order) and the verified initial checkpoint.
    A custom factory can consume arbitrary config and has no replay-bound
    implementation identity, so do not attest such a normalized history.
    """
    if start["mode"] not in BUILTIN_MODES:
        return None
    opening = {k: v for k, v in start.items() if k != "interval"}
    if start["mode"] in ("match", "arena"):
        opening["config"] = {k: v for k, v in start["config"].items() if k != "interval"}
    played = digest(["sim.evidence.played-history", PLAYED_HISTORY_VERSION,
                     engine, opening, initial])
    before = initial["tick"]
    for i, row in enumerate(log):
        # Only the terminal frame may have requested time which never ran.
        # Keep the complete joint frame, including orders, receipts, events,
        # world state and all observations, even when it ends immediately.
        if terminal_tick is not None and i == len(log) - 1:
            elapsed = terminal_tick - before
            require(0 <= elapsed <= row["ticks"], "inconsistent replay terminal clock")
            row = dict(row, ticks=elapsed)
        played = digest([played, row])
        before = row["checkpoint"]["tick"]
    return played


def export(blob, *, family=None, origins=None, limits=Limits(), factories=None):
    """Replay an archive completely and return its input and referee documents."""
    envelope = decode(blob, limits)
    require(type(envelope) is dict and "payload" in envelope, "expected a session archive")
    try:
        seats = [int(k) for k in envelope["payload"]["initial"]["observations"]]
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ReplayError("invalid session archive") from exc
    require(seats, "archive has no seats")
    frames = {}
    for seat in seats:  # each pass verifies the whole recording before returning
        frames[seat] = []
        session = reconstruct(Session, envelope, limits, factories=factories,
                              capture=(seat, frames[seat]))
    require(family is None or type(family) is str and family.strip() and "\0" not in family,
            "invalid family")
    origins = _origins(origins, session.seats)
    body, world, log = envelope["payload"], session._world, session._log
    turn = session.turn

    turns = [(frames[session.seats[0]][i].step.tick, {int(k): v for k, v in row["orders"].items()})
             for i, row in enumerate(log)]
    book = accounting.summarize(world, partial=True)["reconciliation"]
    payments = _payments(world.events, turns)

    # Equal states mean equal openings and equal joint histories, so ancestry needs no claim.
    start = body["start"]
    states = [digest([start, body["initial"]])]
    for row in log:
        states.append(digest([states[-1], row]))
    engine = engine_fingerprint()
    played_history = _played_history(start, body["initial"], log, engine,
                                     turn.tick if session.done else None)
    control = {}
    for seat in session.seats:
        external = {seat in row["external"] for row in log}
        built_in = "native" if seat in session._native else "hold"
        control[seat] = sorted({"external" if e else built_in for e in external} or {built_in})

    shared = set() if book["ok"] else {"accounting_mismatch"}
    if family is None:
        shared.add("family_missing")
    source = {k: _origin_codes(control[k], origins.get(str(k))) for k in session.seats}
    # Every seat shapes the ending, so one tainted seat taints everybody's outcome.
    outcome = shared.union(*source.values())
    terminal = _terminal(world, turn)
    refusal = _ending_refusal(terminal)
    terminal["decided"] = refusal is None
    if refusal:
        outcome.add(refusal)

    inputs = {k: [] for k in session.seats}
    rows, refusals = [], {k: Counter() for k in session.seats}
    clean = Counter()
    for i, ((tick, batches), row) in enumerate(zip(turns, log, strict=True)):
        seats = {}
        for seat, orders in batches.items():
            name = digest([states[i], seat])
            view = asdict(frames[seat][i].view)
            receipts = [asdict(r) for r in frames[seat][i + 1].receipts]
            codes = set(shared)
            if seat in row["external"]:
                codes |= source[seat]
            elif seat not in session._native:
                codes.add("no_decision")  # standing orders continue; nobody chose anything
            if not all(r["accepted"] for r in receipts):
                codes.add("order_rejected")
            if any(p["status"] == "unknown" for p in payments[i][seat]):
                codes.add("payment_unknown")
            inputs[seat].append(dict(decision=name, seat=seat, tick=tick, view=view))
            seats[str(seat)] = dict(decision=name, view_sha256=digest(view), orders=orders,
                                    receipts=receipts, payments=payments[i][seat],
                                    refusals=sorted(codes))
            refusals[seat].update(codes)
            clean[seat] += not codes
        rows.append(dict(turn=i, tick=tick, ticks=row["ticks"], state=states[i],
                         external=row["external"], seats=seats))
    identity = dict(match=envelope["sha256"], root=states[0], family=family, seed=start["seed"])
    docs = {str(k): _plain(dict(schema=INPUTS, **identity, seat=k, hz=session.hz, rows=inputs[k]))
            for k in session.seats}
    audit = {str(k): dict(
        policy=dict(decisions=len(inputs[k]), without_refusal=clean[k],
                    refusals=dict(sorted(refusals[k].items()))),
        value=sorted(outcome), q=sorted(outcome | {"fork_missing"})) for k in session.seats}
    referee = dict(
        schema=REFEREE, training_eligible=False, source="sim", **identity,
        # Everything about the opening except which side it was mirrored to.
        opening=digest({k: v for k, v in start.items() if k not in ("reverse", "interval")}),
        mode=start["mode"], reverse=start["reverse"], engine=engine,
        rules=dict(fingerprint=world.rules.fingerprint, label=world.rules.label),
        inputs={k: digest(doc) for k, doc in docs.items()},
        origins={str(k): dict(control=control[k], declared=origins.get(str(k)))
                 for k in session.seats},
        legal_menu=None,  # the engine judges submitted orders; it does not enumerate a menu
        reconciliation=dict(ok=book["ok"], checks=book["checks"]),
        turns=rows, final_state=states[-1], played_history=played_history,
        played_history_version=PLAYED_HISTORY_VERSION,
        terminal=terminal, audit=audit)
    return dict(inputs=docs, referee=_plain(referee))


def _differences(actual, expected, path=""):
    if type(actual) is not type(expected):
        yield path or "."
    elif type(actual) is dict:
        for key in sorted(actual.keys() | expected.keys()):
            if key not in actual or key not in expected:
                yield f"{path}.{key}"
            else:
                yield from _differences(actual[key], expected[key], f"{path}.{key}")
    elif type(actual) is list:
        if len(actual) != len(expected):
            yield f"{path}[]"
        for i, (a, b) in enumerate(zip(actual, expected)):
            yield from _differences(a, b, f"{path}[{i}]")
    elif actual != expected:
        yield path


def verify(evidence, blob, *, family=None, origins=None, **options):
    """Paths where an export disagrees with its archive. Family and origins are declared,
    not replayed, so the reader must supply the values it trusts."""
    return list(_differences(evidence, export(blob, family=family, origins=origins, **options)))


def script_evidence(match):
    """Archive and origins of a ``ScriptMatch``. Its seats always stay diagnostic."""
    report, origins = match.report(), {}
    for seat, row in report["scripts"].items():
        helped = set()
        for name in (*row["accepted"], *row["rejected"]):
            head = name.removeprefix("livestock/").split("/")[0]
            if head in ("manager", "helper", "scout", "retreat", "builder", "approach",
                        "reaction", "groups"):
                helped.add(head)
        origins[seat] = dict(controller=report["inputs"]["scripts"][seat]["script"],
                             input="seat-view", assists=sorted(helped), diagnostic=True,
                             approximations=sorted(match.approximation_counts(int(seat))))
    for seat in report["inputs"]["idle"]:
        origins[str(seat)] = dict(controller=digest("idle"), input="seat-view", assists=[],
                                  approximations=[], diagnostic=False)
    return match._game.dumps(), origins


# --- several archives ---

def _recorded_history(referee):
    """Opening plus full command/checkpoint chain, not a physical final state.

    The archive checksum also includes the control assignment for the NEXT
    frame. Changing it after saving the last frame is not another played game.
    Neither unused default scheduling settings nor unexecuted terminal time
    are a second played recording. The normalized chain itself binds the
    opening: adding the raw root here would reintroduce the ignored defaults.
    Only the current version is a verified identity; unversioned (legacy)
    hashes and unknown factory implementations need re-export or refusal.
    """
    played = referee.get("played_history")
    if (referee.get("mode") in BUILTIN_MODES
            and type(referee.get("played_history_version")) is int
            and referee["played_history_version"] == PLAYED_HISTORY_VERSION
            and type(played) is str and len(played) == 64
            and not set(played) - set("0123456789abcdef")):
        return played
    return None


def _continuation_refusals(rows, at):
    """Check the controlled conditions AFTER the common intervention.

    Native decisions in match/arena are recomputed by replay from the same
    pinned engine and opening; they may react differently to different Views.
    External callbacks/manual commands are NOT recomputed by replay. A common
    source declaration alone cannot prove the same policy or random stream.
    Only an identical complete, timed, actually submitted external command
    tape establishes a controlled open-loop continuation for this format.
    """
    codes = set()
    if any(r["mode"] not in BUILTIN_MODES for r in rows):
        # Custom host factories are not identified by the engine/opening hash.
        codes.add("fork_continuation_unverified")
    after = [r["turns"][at + 1:] for r in rows]
    # While at least two branches are still running, keep the same decision
    # clock and assignments. Natural endings may end one native/held branch
    # earlier; no comparison of its nonexistent later commands is possible.
    for index in range(max(map(len, after), default=0)):
        turns = [t[index] for t in after if index < len(t)]
        if len({digest([t["tick"], t["ticks"], t["external"]]) for t in turns}) > 1:
            codes.add("fork_incomparable")
    # A longer surviving branch can keep running the same fixed cadence.
    # A changed host cadence after another arm is no longer observable is
    # not proved by a digest of its native policy or the original opening.
    if len({len(t) for t in after}) > 1 and len({t["ticks"] for turns in after for t in turns}) > 1:
        codes.add("fork_continuation_unverified")

    def external_tape(turns):
        tape = []
        for t in turns:
            # Include empty choices by active external seats. Inactive seats
            # have no command batch and do not contribute a decision.
            active = [[s, t["seats"][str(s)]["orders"]] for s in t["external"]
                      if str(s) in t["seats"]]
            if active:
                tape.append([t["tick"], t["ticks"], t["external"], active])
        return tape

    if len({digest(external_tape(turns)) for turns in after}) > 1:
        codes.add("fork_continuation_unverified")
    return codes


def compare_forks(referees):
    """Judge one intervention: same parent, one seat, legal and really different execution.

    The whole group is refused together. One unpaid control is legitimate;
    every pair must differ in the actual debit multiset, not the order of
    entries in a command list or an invented menu.
    """
    codes, rows = set(), list(referees)
    if len(rows) < 2:
        codes.add("fork_missing")
    if len({r["match"] for r in rows}) < len(rows):
        codes.add("match_duplicate")
    if len({(r["root"], r["final_state"]) for r in rows}) < len(rows):
        codes.add("match_duplicate")
    histories = [_recorded_history(r) for r in rows]
    if None in histories:
        codes.add("recording_history_unverified")
    proved = [h for h in histories if h is not None]
    if len(set(proved)) < len(proved):
        codes.add("match_duplicate")
    result = dict(schema=FORK, training_eligible=False, parent=None, tick=None, seat=None,
                  branches=[], refusals=[])
    for name in ("engine", "rules", "root", "family", "seed", "origins", "mode"):
        if len({digest(r[name]) for r in rows}) > 1:
            codes.add("fork_incomparable")
    for r in rows:
        codes |= set(r["audit"][min(r["audit"])]["value"]) - TERMINAL_CODES
    states = [[t["state"] for t in r["turns"]] + [r["final_state"]] for r in rows]
    at = -1  # last state shared by every branch
    while rows and all(len(s) > at + 1 for s in states) and len({s[at + 1] for s in states}) == 1:
        at += 1
    turns = [r["turns"][at] for r in rows if 0 <= at < len(r["turns"])]
    if len(rows) > 1 and len(turns) < len(rows):
        codes.add("fork_incomparable")
    elif len(rows) > 1:
        result.update(parent=turns[0]["state"], tick=turns[0]["tick"])
        if len({s[at + 1] for s in states}) < len(rows):
            codes.add("fork_duplicate_action")
        seats = [k for k in turns[0]["seats"]
                 if len({digest(t["seats"][k]["orders"]) for t in turns}) > 1]
        if len(seats) != 1 or len({digest([t["ticks"], t["external"]]) for t in turns}) > 1:
            codes.add("fork_incomparable")
        codes.update(_continuation_refusals(rows, at))
        if len(seats) == 1:
            seat = seats[0]
            result["seat"] = int(seat)
            debits = []
            for r, t in zip(rows, turns, strict=True):
                own = t["seats"][seat]
                if not all(x["accepted"] for x in own["receipts"]):
                    codes.add("order_rejected")
                paid = [[o["item"], p["event"], p["cost"]]
                        for o, p in zip(own["orders"], own["payments"], strict=True)
                        if p["status"] == "paid"]
                if any(p["status"] == "unknown" for p in own["payments"]):
                    codes.add("payment_unknown")
                if any(p.get("refund") for p in own["payments"]):
                    codes.add("payment_refunded")
                # Sorting canonical entries preserves multiplicity (two
                # actual payments are not one) but ignores issuing order.
                debits.append(digest(sorted(paid, key=encode)))
                result["branches"].append(dict(match=r["match"], orders=own["orders"],
                                               payments=own["payments"], terminal=r["terminal"]))
            if len(set(debits)) < len(debits):
                codes.add("fork_no_executed_difference")
    if any(not r["terminal"]["decided"] or _ending_refusal(r["terminal"]) for r in rows):
        codes.add("fork_undecided")
    result["refusals"] = sorted(codes)
    return _plain(result)


def audit_set(referees):
    """Conflicts that would let one opening reach two partitions. Assigns no partition."""
    rows, codes = list(referees), defaultdict(set)

    def clash(key, value, code, *, skip_missing=False):
        groups = defaultdict(list)
        for i, r in enumerate(rows):
            identity = key(r)
            if skip_missing and identity is None:
                continue
            groups[identity].append(i)
        for members in groups.values():
            if len({value(i) for i in members}) > 1:
                for i in members:
                    codes[i].add(code)

    clash(lambda r: r["match"], lambda i: i, "match_duplicate")
    clash(lambda r: (r["root"], r["final_state"]), lambda i: i, "match_duplicate")
    clash(_recorded_history, lambda i: i, "match_duplicate", skip_missing=True)
    clash(lambda r: r["seed"], lambda i: rows[i]["family"], "opening_crosses_families")
    clash(lambda r: r["opening"], lambda i: rows[i]["family"], "opening_crosses_families")
    clash(lambda r: r["family"], lambda i: rows[i]["seed"], "family_mixes_seeds")
    clash(lambda r: None, lambda i: rows[i]["engine"], "engine_mixed")
    clash(lambda r: None, lambda i: rows[i]["rules"]["fingerprint"], "rules_mixed")
    for i, r in enumerate(rows):
        if r["family"] is None:
            codes[i].add("family_missing")
        if _recorded_history(r) is None:
            codes[i].add("recording_history_unverified")
    return [dict(match=r["match"], refusals=sorted(codes[i])) for i, r in enumerate(rows)]


# --- a public scene on the bundled reference rules. A real engine run, not a sample bank. ---

def scene(foes=("ram", "scout"), *, seed=29, mirror=False):
    """One barracks against a small raid. ``mirror`` gives each side the other seat."""
    home, away = (2, 1) if mirror else (1, 2)
    return {"schema": "sim.scenario.v1", "map": {"width": 32, "height": 20}, "seed": seed,
            "victory": "conquest", "limit_s": 150,
            "slots": [{"id": k, "age": 2, "stock": [200, 200, 100, 0]} if k == home
                      else {"id": k, "age": 3} for k in (1, 2)],
            "units": [{"label": "barracks", "owner": home, "kind": "barracks", "pos": [8.5, 10.5]},
                      {"label": "house", "owner": home, "kind": "house", "pos": [4, 10]},
                      *({"label": f"foe{i}", "owner": away, "kind": kind, "pos": [17.5, 9.5 + i]}
                        for i, kind in enumerate(foes))]}


def scene_branches(foes=("ram", "scout"), *, seed=29, mirror=False,
                   choices=("militia", "spearman", None)):
    """Archives of sibling decisions from one parent. Later turns hold standing orders."""
    home, away = (2, 1) if mirror else (1, 2)
    parent = Session.scenario(scene(foes, seed=seed, mirror=mirror), manual=(1, 2), interval=5)
    raid = [Order(u.id, "assault", point=(8.5, 10.5)) for u in parent.observe(away).own]
    parent.step({home: [], away: raid}, ticks=4)
    barracks = next(u.id for u in parent.observe(home).own if u.kind == "barracks")
    blobs = []
    for item in choices:
        branch = parent.fork(manual=(1, 2))
        branch.step({home: [Order(barracks, "train", item=item)] if item else [], away: []})
        branch.control()
        while not branch.done:
            branch.step()
        blobs.append(branch.dumps())
    return blobs


def scene_origins():
    row = dict(controller=digest("public-scene-script-v1"), input="seat-view", assists=[],
               approximations=[], diagnostic=False)
    return {"1": row, "2": row}


def smoke():
    """Run, export, replay-verify and compare. Reports evidence, never a learning result."""
    groups, every, stable, checked = [], [], True, True
    for foes, seed in ((("ram", "scout"), 29), (("ram",), 31)):
        for mirror in (False, True):
            options = dict(family=f"public-raid-{seed}", origins=scene_origins())
            blobs = scene_branches(foes, seed=seed, mirror=mirror)
            stable &= blobs == scene_branches(foes, seed=seed, mirror=mirror)
            evidence = [export(blob, **options) for blob in blobs]
            checked &= not any(verify(e, b, **options)
                               for e, b in zip(evidence, blobs, strict=True))
            referees = [e["referee"] for e in evidence]
            every += referees
            fork = compare_forks(referees)
            groups.append(dict(
                family=options["family"], mirror=mirror, seat=fork["seat"], tick=fork["tick"],
                branches=[dict(orders=[f"{o['verb']}:{o['item']}" for o in b["orders"]],
                               paid=[p["cost"] for p in b["payments"] if p["status"] == "paid"],
                               terminal=b["terminal"]["status"]) for b in fork["branches"]],
                refusals=fork["refusals"]))
    policy, value = Counter(), Counter()
    seats = [row for r in every for row in r["audit"].values()]
    for row in seats:
        policy.update(row["policy"]["refusals"])
        value.update(row["value"])
    links = [c for row in audit_set(every) for c in row["refusals"]]
    expected = [[], [], ["fork_undecided"], ["fork_undecided"]]
    passed = stable and checked and not links and [g["refusals"] for g in groups] == expected
    return dict(
        schema=SMOKE, status="PASS" if passed else "FAIL", training_eligible=False,
        source="public scenario on bundled reference rules", engine=every[0]["engine"],
        matches=len(every), repeat_stable=stable, replay_verified=checked, set_refusals=links,
        policy=dict(decisions=sum(r["policy"]["decisions"] for r in seats),
                    without_refusal=sum(r["policy"]["without_refusal"] for r in seats),
                    refusals=dict(sorted(policy.items()))),
        value=dict(trajectories=len(seats), without_refusal=sum(not r["value"] for r in seats),
                   refusals=dict(sorted(value.items()))),
        q=dict(groups=len(groups), without_refusal=sum(not g["refusals"] for g in groups),
               refusals=dict(sorted(Counter(c for g in groups for c in g["refusals"]).items()))),
        forks=groups, evidence_sha256=digest(every),
        cross_repository=dict(status="BLOCKED", reason="bot_reader_and_fit_not_run_here"))


# --- files and commands ---

def write(evidence, directory):
    """Separate files: encode only the selected seat document's ``rows[].view``."""
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)

    def private(path, doc):
        # Exclusive from creation, never chmod an existing file or alter the process umask.
        with open(path, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
            stream.write(document(doc, Limits()))

    for seat, doc in evidence["inputs"].items():
        private(directory / f"inputs-seat{int(seat)}.json", doc)
    private(directory / "referee.json", evidence["referee"])


def _load(path, schema):
    envelope = read(path, Limits())
    keys(envelope, "payload", "sha256")
    require(digest(envelope["payload"]) == envelope["sha256"], "evidence digest mismatch")
    require(type(envelope["payload"]) is dict and envelope["payload"].get("schema") == schema,
            "unsupported evidence schema")
    return envelope["payload"]


def load(directory):
    directory = Path(directory)
    referee = _load(directory / "referee.json", REFEREE)
    inputs = {seat: _load(directory / f"inputs-seat{int(seat)}.json", INPUTS)
              for seat in referee["inputs"]}
    require({k: digest(v) for k, v in inputs.items()} == referee["inputs"],
            "inputs do not belong to this referee record")
    return dict(inputs=inputs, referee=referee)


def _command(ns):
    if ns.command == "smoke":
        result = smoke()
        return result, 0 if result["status"] == "PASS" else 1
    if ns.command == "fork":
        referees = [load(path)["referee"] for path in ns.evidence]
        result = dict(compare_forks(referees), links=audit_set(referees))
        refused = result["refusals"] or any(r["refusals"] for r in result["links"])
        return result, 3 if refused else 0
    if ns.archive is None or not Path(ns.archive).is_file():
        reason = "no_archive" if ns.archive is None else "archive_not_found"
        return dict(status="BLOCKED", reason=reason, training_eligible=False), 3
    blob = Path(ns.archive).read_bytes()
    origins = None if ns.origins is None else read(ns.origins, Limits())
    options = dict(family=ns.family, origins=origins)
    if ns.command == "verify":
        paths = verify(load(ns.evidence), blob, **options)
        return dict(status="MISMATCH" if paths else "MATCH", differences=paths[:50],
                    count=len(paths)), 1 if paths else 0
    evidence = export(blob, **options)
    write(evidence, ns.output)
    referee = evidence["referee"]
    return dict(status="EXPORTED", training_eligible=False, match=referee["match"],
                terminal=referee["terminal"], audit=referee["audit"]), 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="tools.rl_training_eligibility",
                                     description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("export", "verify"):
        command = sub.add_parser(name)
        command.add_argument("--archive", help="sim.session archive")
        command.add_argument("--family", help="opening family shared by mirrors and forks")
        command.add_argument("--origins", help="JSON declaration for externally driven seats")
        if name == "export":
            command.add_argument("--output", required=True, help="new directory")
        else:
            command.add_argument("--evidence", required=True, help="exported directory")
    command = sub.add_parser("fork")
    command.add_argument("evidence", nargs="+", help="exported directories of sibling branches")
    sub.add_parser("smoke")
    try:
        result, code = _command(parser.parse_args(argv))
    except (ReplayError, OSError, KeyError, TypeError, ValueError) as exc:
        result, code = dict(status="INVALID", training_eligible=False, detail=str(exc)), 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
