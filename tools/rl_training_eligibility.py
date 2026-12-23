"""Fail-closed eligibility gate for policy, value and Q samples, plus a synthetic smoke.

Nothing here runs the simulator, a GPU or a real training job. A bundle holds recorded
evidence, never labels: targets are derived only after every check passed. Samples of
real games are always refused with ``provenance_unverified`` until a replay verifier
exists, so a well-formed file cannot promote itself to training data.
See docs/rl-training-eligibility.md.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict, fields
import json
from math import exp, fsum
from pathlib import Path
from random import Random
import sys

from sim.model import Contact, Order, Own, View
from sim.rules import RESOURCES
from sim.session.codec import Limits, ReplayError, decode, digest, document, encode, read
from sim.session.orders import Receipt

SCHEMA = "rl.samples.v1"
REPORT = "rl.eligibility.v1"
HEADS = ("policy", "value", "q")
SPLITS = ("train", "dev", "calibration")
UNDECIDED = {"timeout": "timeout", "running": "pending"}
# Order verb -> the engine event written only after the price left the stock.
PAYMENT_EVENT = {"train": "queued", "research": "queued", "build": "foundation",
                 "renew": "reseeding"}
EVENT_FIELDS = {
    "queued": {"tick", "event", "actor", "item", "cost"},
    "foundation": {"tick", "event", "actor", "builder", "cost"},
    "reseeding": {"tick", "event", "actor", "owner", "builder", "cost"},
    "cancelled": {"tick", "event", "actor", "item", "refund"},
}
LABEL_FIELDS = frozenset((
    "label", "labels", "target_value", "reward", "return", "returns", "outcome", "result",
    "winner", "winners", "won", "advantage", "value", "q", "q_value", "terminal", "status"))
VIEW_FIELDS, OWN_FIELDS, CONTACT_FIELDS, ORDER_FIELDS, RECEIPT_FIELDS = (
    frozenset(f.name for f in fields(cls)) for cls in (View, Own, Contact, Order, Receipt))
GAME_FIELDS = frozenset((
    "id", "pair", "side", "seed", "config", "origin", "sealed", "engine", "rules", "data",
    "teams", "approximations", "assists", "terminal", "split"))
SAMPLE_FIELDS = frozenset((
    "id", "game", "seat", "tick", "source", "visible", "executor", "action", "receipt",
    "payment", "fork"))
BRANCH_FIELDS = frozenset((
    "prefix", "seed", "continuation", "executor", "approximations", "assists", "action",
    "receipt", "payment", "terminal"))


class Malformed(ValueError):
    """A record without the exact expected shape. Never guess a default for it."""


def _want(condition, message):
    if not condition:
        raise Malformed(message)


def _shape(row, names, what):
    _want(type(row) is dict, f"{what} is not an object")
    _want(set(row) == set(names), f"{what} fields differ: {sorted(set(row) ^ set(names))}")


def _int(value, low=0):
    _want(type(value) is int and value >= low, f"expected an integer >= {low}")
    return value


def _text(value):
    _want(type(value) is str and value != "", "expected non-empty text")
    return value


def _hex(value):
    _want(type(value) is str and len(value) == 64 and not set(value) - set("0123456789abcdef"),
          "expected a SHA-256 digest")


def _names(value):
    _want(type(value) is list and all(type(v) is str and v for v in value), "expected a name list")


def _price(value):
    _want(type(value) is list and len(value) == len(RESOURCES), "expected one cost per resource")
    for amount in value:
        _int(amount)
    return value


def _scalar(value):
    _want(value is None or type(value) in (int, float, str, bool), "expected a plain value")


def _point(value):
    _want(type(value) is list and len(value) == 2 and all(type(v) in (int, float) for v in value),
          "expected a coordinate pair")


def _order(row):
    for name in ORDER_FIELDS - {"point"}:
        _scalar(row[name])
    if row["point"] is not None:
        _point(row["point"])


# --- evidence checks. Each returns a set of stable refusal codes. ---

def _terminal(raw, teams):
    """Return "win", "draw", "timeout" or "running". Raise on a contradictory ending."""
    _shape(raw, ("status", "winners", "tick"), "terminal")
    _int(raw["tick"])
    status, winners = raw["status"], raw["winners"]
    _want(status in ("win", "draw", *UNDECIDED), "unknown terminal status")
    _want(type(winners) is list and all(type(k) is int for k in winners), "invalid winners")
    if status == "win":
        # The engine always lists every seat of the single surviving side.
        sides = {teams.get(str(k)) for k in winners}
        _want(len(sides) == 1 and None not in sides, "winners are not one side")
        side = {int(k) for k, team in teams.items() if team in sides}
        _want(len(winners) == len(side) and set(winners) == side, "winning side is incomplete")
        _want(len(side) < len(teams), "every seat won")
    else:
        _want(not winners, f"{status} cannot have winners")
    return status


def _outcome(terminal, seat):
    return 0.5 if terminal["status"] == "draw" else float(seat in terminal["winners"])


def _game(raw):
    _shape(raw, GAME_FIELDS, "game")
    for name in ("id", "pair", "engine"):
        _text(raw[name])
    _want(type(raw["side"]) is int and raw["side"] in (0, 1), "side must be 0 or 1")
    _int(raw["seed"])
    for name in ("config", "rules", "data"):
        _hex(raw[name])
    _want(raw["origin"] in ("synthetic", "engine"), "unknown origin")
    _want(type(raw["sealed"]) is bool, "sealed must be explicit")
    teams = raw["teams"]
    _want(type(teams) is dict and len(teams) >= 2, "expected a side for every seat")
    for seat, team in teams.items():
        _want(seat.isascii() and seat.isdigit() and str(int(seat)) == seat and int(seat) > 0,
              "invalid seat")
        _want(type(team) is int, "invalid side")
    _names(raw["approximations"])
    _names(raw["assists"])
    _want(raw["split"] is None or raw["split"] in SPLITS, "unknown split")


def _dispatch(executor, approximations, assists):
    _text(executor)
    _names(approximations)
    _names(assists)
    codes = set()
    if approximations:
        codes.add("simulation_approximate")
    if assists or executor == "assist":
        codes.add("assisted_dispatch")
    if executor == "teacher":
        codes.add("teacher_source")
    elif executor not in ("policy", "assist"):
        codes.add("executor_not_policy")
    return codes


def _observation(raw):
    """Only one seat's plain engine View. Module views stay refused until reviewed."""
    codes, view, seat = set(), raw["visible"], raw["seat"]
    _shape(raw["source"], ("kind", "seat"), "source")
    if raw["source"]["kind"] != "seat-view":
        codes.add("observation_source")
    if raw["source"]["seat"] != seat:
        codes.add("observation_seat")
    _want(type(view) is dict and VIEW_FIELDS <= set(view), "observation is incomplete")

    def extra(row, allowed):
        _want(type(row) is dict and allowed <= set(row), "observed object is incomplete")
        for name in set(row) - allowed:
            codes.add("label_leak" if name in LABEL_FIELDS else "observation_hidden_field")

    extra(view, VIEW_FIELDS)
    if view["owner"] != seat:
        codes.add("observation_seat")
    if _int(view["tick"]) > raw["tick"]:
        codes.add("observation_future")
    elif view["tick"] < raw["tick"]:
        codes.add("observation_stale")
    _int(view["hz"], 1)
    _int(view["age"], 1)
    _int(view["pop"])
    _int(view["limit"])
    _price(view["stock"])
    # Nothing may hide inside an allowed field either.
    lists = ("allies", "techs", "building_workers", "active_players", "disabled")
    for name in (*lists, "own", "visible", "memory", "resources"):
        _want(type(view[name]) is list, f"{name} is not a list")
    for name in lists:
        kind = str if name in ("techs", "disabled") else int
        _want(all(type(v) is kind for v in view[name]), f"invalid {name}")
    _int(view["pop_cap"])
    _want(type(view["civ"]) is str, "invalid civilization")
    for row in view["resources"]:
        _want(type(row) is list and len(row) == 6, "invalid resource row")
        _point(row[2])
        for value in (*row[:2], *row[3:]):
            _scalar(value)
    for row in view["own"]:
        extra(row, OWN_FIELDS)
        _int(row["id"], 1)
        extra(row["order"], ORDER_FIELDS)
        _order(row["order"])
        _point(row["pos"])
        _want(type(row["queue"]) is list and all(type(v) is str for v in row["queue"]),
              "invalid queue")
        for name in OWN_FIELDS - {"order", "pos", "queue"}:
            _scalar(row[name])
    for row in (*view["visible"], *view["memory"]):
        extra(row, CONTACT_FIELDS)
        _point(row["pos"])
        for name in CONTACT_FIELDS - {"pos"}:
            _scalar(row[name])
        if _int(row["owner"], 1) == seat:
            codes.add("observation_seat")
        if _int(row["tick"]) > view["tick"]:
            codes.add("observation_future")
    return codes


def _payment(raw, action, seat, tick, stock):
    """Exactly one engine debit for this command, on time, affordable and not refunded."""
    if raw is None:
        return {"payment_missing"}
    _shape(raw, ("trace", "events"), "payment")
    codes, paid = set(), []
    if raw["trace"] != "complete":
        codes.add("payment_incomplete")
    _want(type(raw["events"]) is list, "payment events are not a list")
    kind = PAYMENT_EVENT[action["verb"]]
    for row in raw["events"]:
        _want(type(row) is dict and type(row.get("event")) is str, "invalid payment event")
        name = row["event"]
        if name not in EVENT_FIELDS:
            codes.add("payment_foreign")
            continue
        _shape(row, EVENT_FIELDS[name], name)
        _int(row["tick"])
        _int(row["actor"], 1)
        _price(row["refund" if name == "cancelled" else "cost"])
        own = (row.get("builder", row["actor"]) == action["actor"]
               and row.get("item", action["item"]) == action["item"]
               and row.get("owner", seat) == seat
               and (name != "reseeding" or row["actor"] == action["target"]))
        if own and name == "cancelled" and kind == "queued":
            codes.add("payment_refunded")
        elif own and name == kind:
            paid.append(row)
        else:
            codes.add("payment_foreign")
    if not paid:
        codes.add("payment_missing")
    if len(paid) > 1:
        codes.add("payment_duplicate")
    for row in paid:
        if row["tick"] != tick:
            codes.add("payment_mistimed")
        if not any(row["cost"]):
            codes.add("payment_empty")
        if any(have < price for have, price in zip(stock, row["cost"], strict=True)):
            codes.add("payment_unaffordable")
    return codes


def _executed(raw, sample, *, must_pay=False):
    """An own command the engine accepted, with its debit when the verb has a price."""
    action, receipt, codes = raw["action"], raw["receipt"], set()
    _shape(action, ORDER_FIELDS, "action")
    _int(action["actor"], 1)
    _text(action["verb"])
    _want(type(action["item"]) is str and type(action["target"]) is int, "invalid action")
    _order(action)
    if action["actor"] not in {row["id"] for row in sample["visible"]["own"]}:
        codes.add("action_actor_unseen")
    if receipt is None:
        codes.add("receipt_missing")
    else:
        _shape(receipt, RECEIPT_FIELDS, "receipt")
        _want(type(receipt["accepted"]) is bool and type(receipt["reason"]) is str,
              "invalid receipt")
        if (receipt["actor"], receipt["verb"]) != (action["actor"], action["verb"]):
            codes.add("receipt_mismatch")
        if not receipt["accepted"] or receipt["reason"]:
            codes.add("receipt_rejected")
    if action["verb"] in PAYMENT_EVENT:
        if action["verb"] != "renew":
            _text(action["item"])
        codes |= _payment(raw["payment"], action, sample["seat"], sample["tick"],
                          sample["visible"]["stock"])
    else:
        if raw["payment"] is not None:
            codes.add("payment_foreign")
        if must_pay:
            codes.add("action_not_payable")
    return codes


def _fork(sample, game):
    """Same prefix, seed and continuation; distinct paid actions; every branch decided."""
    branches = sample["fork"]
    if branches is None:
        return {"fork_missing"}
    _want(type(branches) is list, "fork is not a branch list")
    codes, seen = set(), set()
    if len(branches) < 2:
        codes.add("fork_single")
    for raw in branches:
        _shape(raw, BRANCH_FIELDS, "branch")
        _hex(raw["prefix"])
        _hex(raw["continuation"])
        codes |= _dispatch(raw["executor"], raw["approximations"], raw["assists"])
        codes |= _executed(raw, sample, must_pay=True)
        try:
            if _terminal(raw["terminal"], game["teams"]) in UNDECIDED:
                codes.add("fork_undecided")
            if raw["terminal"]["tick"] < sample["tick"]:
                codes.add("fork_incomparable")
        except Malformed:
            codes.add("terminal_invalid")
        first = branches[0]
        if ((raw["prefix"], raw["continuation"]) != (first["prefix"], first["continuation"])
                or raw["seed"] != game["seed"]):
            codes.add("fork_incomparable")
        key = _action_key(raw["action"])
        if key in seen:
            codes.add("fork_duplicate_action")
        seen.add(key)
    # The first branch is the recorded game itself, never a relabelled substitute.
    if not branches or any(encode(branches[0][k]) != encode(v) for k, v in (
            ("action", sample["action"]), ("receipt", sample["receipt"]),
            ("payment", sample["payment"]), ("terminal", game["terminal"]))):
        codes.add("fork_unanchored")
    return codes


# --- whole-bundle checks: identity, side swaps and partitions. ---

def _links(games):
    """Refusals for each game index caused by other games in the bundle."""
    codes = defaultdict(set)

    def mark(rows, code):
        for i, _ in rows:
            codes[i].add(code)

    def group(key):
        result = defaultdict(list)
        for i, game in games:
            result[key(game)].append((i, game))
        return result.values()

    def identity(game):
        return tuple(game[k] for k in ("engine", "rules", "data"))

    for rows in group(lambda g: g["id"]):
        if len(rows) > 1:
            mark(rows, "game_duplicate")
    for rows in group(lambda g: g["pair"]):
        if sorted(g["side"] for _, g in rows) != [0, 1]:
            mark(rows, "pair_duplicate" if len({g["side"] for _, g in rows}) < len(rows)
                 else "pair_incomplete")
        if len({(g["seed"], g["config"], *identity(g)) for _, g in rows}) > 1:
            mark(rows, "pair_mismatch")
        if len({g["split"] for _, g in rows}) > 1:
            mark(rows, "split_leak_pair")
    for rows in group(lambda g: (g["seed"], g["config"], *identity(g))):
        if len({g["pair"] for _, g in rows}) > 1:
            mark(rows, "pair_duplicate")
    for rows in group(lambda g: g["seed"]):
        if len({g["split"] for _, g in rows}) > 1:
            mark(rows, "split_leak_seed")
    if len({identity(g) for _, g in games}) > 1:
        mark(games, "fingerprint_mixed")
    for i, game in games:
        if game["split"] is None:
            codes[i].add("split_unassigned")
        if game["sealed"]:
            codes[i].add("source_sealed")
        if game["origin"] != "synthetic":
            codes[i].add("provenance_unverified")
        if game["approximations"]:
            codes[i].add("simulation_approximate")
        if game["assists"]:
            codes[i].add("assisted_dispatch")
        try:
            _terminal(game["terminal"], game["teams"])
        except Malformed:
            codes[i].add("terminal_invalid")
    return codes


def assign_splits(games, salt="rl-split-v1"):
    """Assign whole components linked by swap pair or seed. Outcomes are never consulted."""
    parent = {}

    def root(node):
        parent.setdefault(node, node)
        while parent[node] != node:
            node = parent[node]
        return node

    for game in games:
        a, b = root(("pair", game["pair"])), root(("seed", game["seed"]))
        parent[max(a, b)] = min(a, b)
    members = defaultdict(set)
    for game in games:
        members[root(("pair", game["pair"]))].add(game["pair"])
    for game in games:
        pairs = sorted(members[root(("pair", game["pair"]))])
        bucket = int(digest([salt, pairs])[:8], 16) % 10
        game["split"] = "train" if bucket < 6 else "dev" if bucket < 8 else "calibration"
    return games


def _sample(raw, games, game_codes):
    common = set()
    _want(type(raw) is dict, "sample is not an object")
    leaked = set(raw) & LABEL_FIELDS
    if leaked:
        common.add("label_leak")
        raw = {k: v for k, v in raw.items() if k not in leaked}
    _shape(raw, SAMPLE_FIELDS, "sample")
    _text(raw["id"])
    _int(raw["seat"], 1)
    _int(raw["tick"])
    index = games.get(_text(raw["game"]))
    if index is None:
        return {head: common | {"game_unknown"} for head in HEADS}
    i, game = index
    if game is None:
        return {head: common | {"game_malformed"} for head in HEADS}
    common |= game_codes[i]
    if str(raw["seat"]) not in game["teams"]:
        common.add("observation_seat")
    common |= _observation(raw) | _dispatch(raw["executor"], [], [])
    result = {head: set(common) for head in HEADS}
    result["policy"] |= _executed(raw, raw)
    if "terminal_invalid" not in common:
        status = game["terminal"]["status"]
        if raw["tick"] > game["terminal"]["tick"]:
            for codes in result.values():
                codes.add("sample_after_terminal")
        if status in UNDECIDED:
            result["value"].add("terminal_" + UNDECIDED[status])
            result["q"].add("terminal_" + UNDECIDED[status])
    result["q"] |= _fork(raw, game)
    return result


def check(bundle):
    """One verdict per sample and head. An empty code list is the only way in."""
    _shape(bundle, ("schema", "games", "samples"), "bundle")
    _want(bundle["schema"] == SCHEMA, "unsupported sample schema")
    _want(type(bundle["games"]) is list and type(bundle["samples"]) is list, "expected lists")
    valid, by_id, broken = [], {}, {}
    for i, raw in enumerate(bundle["games"]):
        try:
            _game(raw)
            valid.append((i, raw))
            by_id.setdefault(raw["id"], (i, raw))
        except Malformed:
            if type(raw) is dict and type(raw.get("id")) is str:
                broken[raw["id"]] = (i, None)
    by_id.update(broken)  # a malformed twin also poisons its valid copy
    game_codes = _links(valid)
    verdicts, ids, places, debits = [], defaultdict(list), defaultdict(list), defaultdict(list)
    helped = defaultdict(set)
    for n, raw in enumerate(bundle["samples"]):
        detail = ""
        try:
            codes = _sample(raw, by_id, game_codes)
        except Malformed as exc:
            codes, detail = {head: {"malformed"} for head in HEADS}, str(exc)
        verdicts.append((n, raw, codes, detail))
        if codes["policy"] & {"malformed", "game_unknown", "game_malformed"}:
            continue  # already refused, and its nested fields were not validated
        # One helped decision taints the ending that every sample of the game would learn.
        helped[raw["game"]] |= codes["policy"] & {"assisted_dispatch", "teacher_source"}
        ids[raw["id"]].append(n)
        places[raw["game"], raw["seat"], raw["tick"], raw["action"]["actor"]].append(n)
        if raw["action"]["verb"] in PAYMENT_EVENT and raw["payment"] is not None:
            for row in raw["payment"]["events"]:
                debits[raw["game"], encode(row)].append(n)
    for _, raw, codes, _ in verdicts:
        if type(raw) is dict and type(raw.get("game")) is str:
            for head in ("value", "q"):
                codes[head] |= helped.get(raw["game"], set())
    for table, code in ((ids, "sample_duplicate"), (places, "sample_duplicate"),
                        (debits, "payment_reused")):
        for rows in table.values():
            if len(set(rows)) > 1:
                for n in rows:
                    for codes in verdicts[n][2].values():
                        codes.add(code)
    return [dict(index=n, id=raw["id"] if type(raw) is dict and type(raw.get("id")) is str else None,
                 detail=detail, **{head: sorted(codes[head]) for head in HEADS})
            for n, raw, codes, detail in verdicts]


# --- export: labels appear here for the first time. ---

def _action_key(action):
    return f"{action['verb']}:{action['item']}"


def features(view):
    """Derived from the seat's own view alone; no game, pair, seed or split identity."""
    allies = set(view["allies"]) | {view["owner"]}
    foes = sum(row["owner"] not in allies for row in view["visible"])
    return [1.0, *(v / 1000 for v in view["stock"]), view["age"] / 4,
            view["pop"] / max(view["limit"], 1), len(view["own"]) / 50, foes / 50,
            view["tick"] / (view["hz"] * 3600)]


def export(bundle):
    """Return (rows, audit) for eligible samples only."""
    verdicts = check(bundle)
    games = {g["id"]: g for g in bundle["games"] if type(g) is dict and type(g.get("id")) is str}
    rows = {head: [] for head in HEADS}
    for verdict, raw in zip(verdicts, bundle["samples"], strict=True):
        for head in HEADS:
            if verdict[head]:
                continue
            game = games[raw["game"]]
            row = dict(id=raw["id"], split=game["split"], x=features(raw["visible"]))
            if head == "policy":
                row["y"] = _action_key(raw["action"])
            elif head == "value":
                row["y"] = _outcome(game["terminal"], raw["seat"])
            else:
                row["y"] = [[_action_key(b["action"]), _outcome(b["terminal"], raw["seat"])]
                            for b in raw["fork"]]
            rows[head].append(row)
    heads = {}
    for head in HEADS:
        counts = Counter(row["split"] for row in rows[head])
        empty = [split for split in SPLITS if not counts[split]]
        heads[head] = dict(
            status="BLOCKED" if empty else "READY", empty_splits=empty,
            samples=len(verdicts), eligible=len(rows[head]),
            coverage=round(len(rows[head]) / len(verdicts), 6) if verdicts else 0.0,
            splits={split: counts[split] for split in SPLITS},
            refusals=dict(sorted(Counter(c for v in verdicts for c in v[head]).items())))
    origins = Counter(str(g.get("origin")) for g in bundle["games"] if type(g) is dict)
    audit = dict(schema=REPORT, input_sha256=digest(bundle), export_sha256=digest(rows),
                 games=len(bundle["games"]), origins=dict(sorted(origins.items())), heads=heads,
                 refused=[v for v in verdicts if any(v[head] for head in HEADS)])
    return rows, audit


# --- a tiny standard-library fit. It proves the chain runs, not that a network improves. ---

def _dot(a, b):
    return fsum(x * y for x, y in zip(a, b, strict=True))


def _sigmoid(z):
    return 1 / (1 + exp(-max(-60.0, min(60.0, z))))


def _logistic(rows, steps=200, rate=1.0, decay=1e-3):
    w = [0.0] * len(rows[0][0])
    for _ in range(steps):
        errors = [(_sigmoid(_dot(w, x)) - y, x) for x, y in rows]
        w = [v - rate * (fsum(e * x[j] for e, x in errors) / len(rows) + decay * v)
             for j, v in enumerate(w)]
    return [round(v, 9) for v in w]


def _brier(pairs):
    return round(fsum((p - y) ** 2 for p, y in pairs) / len(pairs), 6)


def _scaled(rows, weights, temperature):
    return [(_sigmoid(_dot(weights[key], x) / temperature), y) for key, x, y in rows]


def _flat(head, rows):
    if head == "value":
        return [("win", r["x"], r["y"]) for r in rows]
    if head == "q":
        return [(key, r["x"], y) for r in rows for key, y in r["y"]]
    return [(r["y"], r["x"], 1.0) for r in rows]


def fit(rows):
    """Fit on train, choose a temperature on calibration. The dev split is not read."""
    model = {}
    for head in HEADS:
        train = _flat(head, [r for r in rows[head] if r["split"] == "train"])
        held = _flat(head, [r for r in rows[head] if r["split"] == "calibration"])
        if not train or not held:
            continue
        keys = sorted({key for key, _, _ in train})
        # Policy is one-vs-rest; value has one key; Q has one regression per action.
        weights = {key: _logistic([(x, float(k == key)) for k, x, _ in train] if head == "policy"
                                  else [(x, y) for k, x, y in train if k == key]) for key in keys}
        known = [row for row in held if row[0] in weights]
        temperature = 1.0
        if head != "policy" and known:
            temperature = min((0.25, 0.5, 1.0, 2.0, 4.0),
                              key=lambda t: (_brier(_scaled(known, weights, t)), t))
        mean = {key: round(fsum(y for k, _, y in train if k == key)
                           / sum(k == key for k, _, _ in train), 9) for key in keys}
        model[head] = dict(weights=weights, temperature=temperature, baseline=mean,
                           majority=min(keys, key=lambda k: (-sum(r[0] == k for r in train), k)))
    return model


def evaluate(model, rows):
    """Held-out dev metrics beside a constant baseline, with unseen actions counted."""
    report = {}
    for head in HEADS:
        dev = [r for r in rows[head] if r["split"] == "dev"]
        if head not in model or not dev:
            report[head] = dict(status="BLOCKED", dev_samples=len(dev))
            continue
        m, flat = model[head], _flat(head, dev)
        known = [row for row in flat if row[0] in m["weights"]]
        entry = dict(status="EVALUATED", dev_samples=len(dev), rows=len(flat),
                     unseen_actions=len(flat) - len(known))
        if head == "policy":
            picks = [min(m["weights"], key=lambda k: (-_dot(m["weights"][k], x), k))
                     for _, x, _ in flat]
            entry["accuracy"] = round(sum(p == r[0] for p, r in zip(picks, flat)) / len(flat), 6)
            entry["baseline_accuracy"] = round(sum(r[0] == m["majority"] for r in flat)
                                               / len(flat), 6)
        elif known:
            entry["brier"] = _brier(_scaled(known, m["weights"], m["temperature"]))
            entry["baseline_brier"] = _brier([(m["baseline"][k], y) for k, _, y in known])
        if head == "q":
            # Only forks whose branches ended differently can rank actions.
            ranked = [r for r in dev if len({y for _, y in r["y"]}) > 1
                      and all(k in m["weights"] for k, _ in r["y"])]
            hits = 0
            for r in ranked:
                best = min(r["y"], key=lambda b: (-_dot(m["weights"][b[0]], r["x"]), b[0]))
                hits += best[1] == max(y for _, y in r["y"])
            entry.update(ranked_forks=len(ranked), ranked_correct=hits)
        report[head] = entry
    return report


# --- synthetic evidence in the engine's own record shapes. Not simulated matches. ---

ITEMS = {"knight": ("stable", 1, (60, 0, 75, 0)), "archer": ("range", 2, (0, 25, 45, 0))}


def synthetic(seed=17, pairs=40):
    """Public toy evidence. Pairs 5-9 of every ten carry one deliberate defect each."""
    games, samples = [], []
    for p in range(pairs):
        rng, defect = Random(f"rl-eligibility/{seed}/{p}"), p % 10
        stocks = {k: [200 + int(rng.random() * 600) for _ in RESOURCES] for k in (1, 2)}
        choice = {k: "knight" if rng.random() < .5 else "archer" for k in (1, 2)}
        luck = rng.random() * 200 - 100
        for side in (0, 1):
            # A swap exchanges the two openings between seats and keeps everything else.
            held = {k: 3 - k if side else k for k in (1, 2)}
            name = f"s{seed}-p{p}-{side}"
            picks = {k: choice[held[k]] for k in held}

            def ending(picks):
                score = {k: _strength(stocks[held[k]], picks[k]) + (luck if held[k] == 1 else 0)
                         for k in held}
                return dict(status="win", winners=[1 if score[1] >= score[2] else 2], tick=4000)

            terminal = ending(picks)
            if defect == 9:
                terminal = dict(status="timeout", winners=[], tick=4800)
            games.append(dict(
                id=name, pair=f"s{seed}-p{p}", side=side, seed=seed * 1000 + p,
                config=digest(["toy-duel", p]), origin="synthetic", sealed=False,
                engine="synthetic-toy-1", rules=digest("toy-rules"), data=digest("toy-data"),
                teams={"1": 1, "2": 2}, assists=[], terminal=terminal, split=None,
                approximations=["market:initial-quotes"] if defect == 6 else []))
            for seat in (1, 2):
                stock, tick = stocks[held[seat]], 400
                # Engine unit ids are global, so the two seats never share a producer.
                own = tuple(Own(uid + 10 * seat, kind, (float(uid), 8.0), 100.0,
                                Order(uid + 10 * seat, "idle"), 0, 0, 0, True, (), 0, "")
                            for kind, uid, _ in ITEMS.values())
                foe = Contact(1, 3 - seat, "scout", (20.0, 20.0), 45.0, tick, True)
                view = View(tick, 4, seat, (seat,), tuple(stock), 3, 30, 60, (), own, (foe,), (),
                            (), active_players=(1, 2), pop_cap=200)
                branches = []
                for item in sorted(ITEMS, key=lambda name: name != picks[seat]):
                    _, actor, price = ITEMS[item]
                    actor += 10 * seat
                    debit = dict(tick=tick, event="queued", actor=actor, item=item, cost=price)
                    branches.append(dict(
                        prefix=digest([name, tick]), seed=seed * 1000 + p,
                        continuation=digest("toy-continuation"), executor="policy",
                        approximations=[], assists=[], action=asdict(Order(actor, "train", item=item)),
                        receipt=asdict(Receipt(actor, "train", True, "")),
                        payment=dict(trace="complete", events=[] if defect == 7 else [debit]),
                        terminal=terminal if item == picks[seat]
                        else dict(status="running", winners=[], tick=4000) if defect == 8
                        else ending({**picks, seat: item})))
                first = branches[0]
                samples.append(dict(
                    id=f"{name}-seat{seat}", game=name, seat=seat, tick=tick,
                    source=dict(kind="seat-view", seat=seat), visible=asdict(view),
                    executor="assist" if defect == 5 else "policy", action=first["action"],
                    receipt=first["receipt"], payment=first["payment"], fork=branches))
    # One JSON round trip leaves the exact types a reader of the file would see.
    return decode(encode(dict(schema=SCHEMA, games=assign_splits(games), samples=samples)), Limits())


def _strength(stock, item):
    food, wood, gold, _ = stock
    return gold + (food if item == "knight" else wood)


# --- files and commands ---

def dumps(bundle):
    return document(bundle, Limits())


def loads(raw):
    envelope = decode(raw, Limits()) if type(raw) in (bytes, str) else raw
    _shape(envelope, ("payload", "sha256"), "envelope")
    _want(digest(envelope["payload"]) == envelope["sha256"], "bundle digest mismatch")
    return envelope["payload"]


def smoke(seed=17, pairs=40):
    """Synthetic export -> CPU fit -> held-out evaluation -> replay from the exported bytes."""
    blob = dumps(synthetic(seed, pairs))
    rows, audit = export(loads(blob))
    model = fit(rows)
    metrics = evaluate(model, rows)
    # Regenerate and recompute everything; compare content, not just counters.
    again = dumps(synthetic(seed, pairs))
    rows2, audit2 = export(loads(again))
    model2 = fit(rows2)
    replay = dict(bundle=blob == again, export=encode(rows) == encode(rows2),
                  audit=encode(audit) == encode(audit2), model=encode(model) == encode(model2),
                  metrics=encode(metrics) == encode(evaluate(model2, rows2)))
    passed = (all(replay.values()) and all(audit["heads"][h]["status"] == "READY"
              and metrics[h]["status"] == "EVALUATED" for h in HEADS))
    codes = Counter(c for v in audit["refused"] for c in {c for h in HEADS for c in v[h]})
    return dict(schema="rl.smoke.v1", status="PASS" if passed else "FAIL", seed=seed, pairs=pairs,
                device="cpu", data="synthetic", bundle_sha256=digest(loads(blob)),
                export_sha256=audit["export_sha256"], model_sha256=digest(model),
                heads=audit["heads"], refused_samples=len(audit["refused"]),
                refusals=dict(sorted(codes.items())), evaluation=metrics, replay=replay,
                real_data=dict(status="BLOCKED", reason="no_real_input"),
                claim="toy chain check only; no evidence of real network improvement")


def inspect(path):
    """Audit a file. Real records remain BLOCKED: see provenance_unverified."""
    if path is None:
        return dict(schema=REPORT, status="BLOCKED", reason="no_real_input"), 3
    if not Path(path).is_file():
        return dict(schema=REPORT, status="BLOCKED", reason="input_not_found"), 3
    try:
        _, audit = export(loads(read(path, Limits())))
    except (Malformed, ReplayError) as exc:
        return dict(schema=REPORT, status="INVALID", reason="unreadable_bundle",
                    detail=str(exc)), 2
    ready = all(audit["heads"][head]["status"] == "READY" for head in HEADS)
    real = audit["origins"].get("engine", 0)
    audit.update(status="READY" if ready else "BLOCKED", real_data=dict(
        status="BLOCKED", reason="provenance_unverified" if real else "no_real_input"))
    return audit, 0 if ready else 3


def main(argv=None):
    parser = argparse.ArgumentParser(prog="tools.rl_training_eligibility", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "synth", "smoke"):
        command = sub.add_parser(name)
        command.add_argument("--output", help="new file; existing files are never overwritten",
                             required=name == "synth")
        if name == "check":
            command.add_argument("--input", help="rl.samples.v1 bundle")
        else:
            command.add_argument("--seed", type=int, default=17)
            command.add_argument("--pairs", type=int, default=40)
    ns = parser.parse_args(argv)
    if ns.command == "synth":
        blob, code = dumps(synthetic(ns.seed, ns.pairs)), 0
    else:
        if ns.command == "check":
            result, code = inspect(ns.input)
        else:
            result = smoke(ns.seed, ns.pairs)
            code = 0 if result["status"] == "PASS" else 1
        blob = (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf8")
    if ns.output:
        with Path(ns.output).open("xb") as stream:
            stream.write(blob)
    else:
        sys.stdout.write(blob.decode("utf8"))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
