"""Which civilization and technology steps lead to every number of a rule profile.

    python -E -S -B -m sim.provenance --rules sim/standard.json --civ cavalry \\
        --tech bloodlines,cavalier_line --target knight

For the referee and for offline work only. ``trace`` runs the same Python code as
``Rules.profile`` with an observer attached. This module records and compares, it never
computes a modifier itself. It writes no files and the simulation never imports it.
``check`` asks three separate questions. ``replay`` compares the values that the steps lead
to with ``Rules.profile``, which may be native. ``shown`` compares the stored result, which is
what gets displayed, with the same profile. ``origins`` compares every recorded source with a
new trace of the same input.
See ``provenance.md`` for the fields and for what a rule profile leaves out.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, fields
from fractions import Fraction
from functools import cache
from itertools import zip_longest
import json
import sys

from .civilizations import INTEGRAL, Effect, resolve
from .rules import RESOURCES, Rules, Spec, Tech

SCHEMA = "sim.provenance.v1"
CHANGED, UNCHANGED, BLOCKED = "changed", "unchanged", "blocked"

# Changes to a seat, a unit or a hit that happen outside ``Rules.profile``.
EXCLUDED = (
    ("sim/auras.py", "range auras on speed, reload and attack, and their healing"),
    ("sim/harvest.py", "worker rates and capacity per source, by civilization and technology too"),
    ("sim/combat.py", "one hit: class matching, group bonus, minimum damage, splash"),
    ("sim/volley.py, sim/bursts.py, sim/attack_clock.py, sim/projectiles.py",
     "garrison arrows, segments, cadence and flight"),
    ("sim/world.py", "civilization housing and free_housing"),
    ("sim/economy.py", "current hit points, paid queues and existing fields after research"),
)


@dataclass(frozen=True, slots=True)
class Step:
    """One field of one definition, before and after one rule.

    ``table`` is types, techs, rates, supplies, lines or panel. A ``lines`` step is only the
    direct link of one name, so its ``after`` may be a rank that is itself replaced.
    ``resolved`` follows the links to their end as they stand after this step. ``panel``
    steps show what that means for everything that is ordered under the name ``target``:
    another ``kind``, and the fields that differ.
    """
    order: int
    turn: int           # 0 for the civilization, then the position in the research order
    path: tuple         # place in the rules document
    table: str
    target: str
    field: str
    operation: tuple    # pairs, as declared by the rule
    before: object
    after: object
    status: str
    reason: str = ""
    resolved: str | None = None     # lines only. None there means a cycle at this moment

    def row(self):
        return {f.name: getattr(self, f.name) for f in fields(self)} | {
            "path": list(self.path), "operation": dict(self.operation)}


@dataclass(frozen=True, slots=True)
class Turn:
    """One researched technology, listed even when it has no steps."""
    turn: int
    tech: str
    repeated: bool
    changed: int
    unmatched: tuple[str, ...]  # names in ``groups`` that ``Rules.apply`` ignores
    premature: tuple[str, ...]  # needed first, but researched later
    absent: tuple[str, ...]     # fixed technology requirements that are not in the order

    def row(self):
        return {f.name: getattr(self, f.name) for f in fields(self)}


@dataclass(frozen=True, slots=True)
class Trace:
    label: str
    fingerprint: str
    civ: str
    researched: tuple[str, ...]
    turns: tuple[Turn, ...]
    steps: tuple[Step, ...]
    result: tuple               # as returned by ``Rules.profile``, still made of plain dicts

    def history(self, name, field=""):
        """Steps behind the present definition of ``name``, following its unit line.

        For a unit these are its own steps until it is replaced, then those of its
        successor. ``field`` selects one field, or ``cost``, ``attacks``, ``armors`` whole.
        """
        if field:
            _known(field)
        types, techs, rates, supplies, _, _ = self.result
        if not any(name in table for table in (types, techs, rates, supplies)):
            raise ValueError(f"unknown target {name!r}")
        kind, out = name, []
        for step in self.steps:
            if step.target not in {"types": (kind,), "lines": (name, kind)}.get(step.table, (name,)):
                continue
            if step.table == "panel" and step.field == "kind":
                kind = step.after
            if not field or _selects(field, step.field):
                out.append(step)
        return tuple(out)

    def final(self, name):
        """The present values behind ``name`` as ``{field: value}``."""
        types, techs, rates, supplies, aliases, _ = self.result
        out = {}
        if name in types:
            kind = aliases.get(name, name)
            out.update({"kind": kind}, **flat(types[kind]))
        if name in techs:
            out.update(flat(techs[name]))
        if name in rates:
            out["rate"] = rates[name]
        if name in supplies:
            out["amount"] = supplies[name][1]
        if not out:
            raise ValueError(f"unknown target {name!r}")
        return out


@cache
def _names(kind):
    return tuple(f.name for f in fields(kind))


def flat(item):
    """One definition as ``{field: value}``, with one key per resource and damage class."""
    out = {}
    for name in _names(type(item)):
        value = getattr(item, name)
        if name == "cost":
            out.update((f"cost.{k}", n) for k, n in zip(RESOURCES, value, strict=True))
        elif name in ("attacks", "armors"):
            out.update((f"{name}.{k}", n) for k, n in value)
        elif name == "effects":
            out[name] = tuple(map(asdict, value))
        elif name != "name":
            out[name] = value
    return out


def _known(field):
    """Refuse a field name that no unit, technology, resource or supply can have."""
    head, _, key = field.partition(".")
    valid = (head in ("kind", "line", "rate", "amount", *_names(Spec), *_names(Tech))
             and head != "name")
    if key or field.endswith("."):
        valid = (key in RESOURCES if head == "cost" else
                 head in ("attacks", "armors") and key.isascii() and key.isdecimal())
    if not valid:
        raise ValueError(f"unknown field {field!r}")


def _selects(wanted, field):
    return field == wanted or field.startswith(wanted + ".")


def _same(a, b):
    return a is b or repr(a) == repr(b)     # 6 and 6.0 are different results


def _why(before, operation):
    """Reason for a declared modifier that left the value alone. Only a label, never a value."""
    rule = dict(operation)
    if rule.get("multiply", 1) == 1 and not rule.get("add"):
        return "neutral"
    if not before and not rule.get("add"):
        return "zero_base"
    # Exact decimals as written in the rules, so 25 * 2 - 25 is not taken for rounding.
    value, factor, plus = (Fraction(str(n)) for n in (before, rule.get("multiply", 1), rule.get("add", 0)))
    return "cancelled" if value * factor + plus == value else "rounded"


def _follow(rules, civ):
    """Plain rules keep every line resolved. All others follow it from name to name."""
    return resolve if rules.extended or civ else lambda lines, name: lines[name]


class _Recorder:
    def __init__(self, rules, civ):
        self.steps, self.turn = [], 0
        self.types, self.lines, self.kinds = dict(rules.types), {}, {}
        self.follow = _follow(rules, civ)

    def add(self, path, table, target, field, operation, before, after, status="", reason="",
            resolved=None):
        if not status:
            status = UNCHANGED if _same(before, after) else CHANGED
            if status == UNCHANGED:
                reason = _why(before, operation)
        self.steps.append(Step(len(self.steps) + 1, self.turn, path, table, target, field,
                               operation, before, after, status, reason, resolved))

    def __call__(self, path, rule, target, before, after):
        section = path[2] if len(path) > 2 else ""
        if not section:
            self.turn += 1
        elif section == "rates":
            self.add(path, "rates", target, "rate", (("multiply", rule),), before, after)
        elif section in ("supplies", "starting_supplies"):
            verb = "add" if section == "supplies" else "set"
            self.add(path, "supplies", target, "amount", ((verb, rule),), before[1], after[1])
        elif section in ("upgrades", "replacements"):
            self.line(path, rule, target, before, after)
        else:
            self.definition(path, rule, target, before, after)

    def definition(self, path, rule, target, before, after):
        table = "types" if hasattr(before, "hp") else "techs"
        if table == "types":
            self.types[target] = after
        old, new = flat(before), flat(after)
        for field, operation in _declared(rule).items():
            self.add(path, table, target, field, operation, old[field], new[field])
        for field, vector, key in (("attack", "attacks", 3 if table == "types" and before.pierce else 4),
                                   ("shield", "armors", 3), ("armor", "armors", 4)):
            if table == "techs" or not getattr(before, vector) or _same(old[field], new[field]):
                continue
            operation, name = (("follows", field),), f"{vector}.{key}"
            if name in old:
                self.add(path, table, target, name, operation, old[name], new[name])
            else:       # the panel moves, but paired damage never reads it
                self.add(path, table, target, name, operation, None, None, UNCHANGED, "no_class")

    def end(self, name):
        """Where the links lead now, or None in a cycle that a later step may still open."""
        try:
            return self.follow(self.lines, name) if name in self.lines else name
        except ValueError:
            return None

    def line(self, path, rule, target, before, after):
        _, wanted = rule
        blocked = after != wanted
        same = before == after
        if not same:
            self.lines[target] = after
        end = self.end(target)
        moved = end != self.kinds.get(target, target)
        self.add(path, "lines", target, "line", (("to", wanted),), before, after,
                 BLOCKED if blocked else UNCHANGED if same else CHANGED,
                 "disabled" if blocked else "already" if same else "" if moved else "direct_only", end)
        if same:
            return
        for name in self.lines:
            old, new = self.kinds.get(name, name), self.end(name)
            if new is None or new == old:
                continue
            self.kinds[name] = new
            operation = (("from", old), ("to", new))
            self.add(path, "panel", name, "kind", operation, old, new)
            left, right = flat(self.types[old]), flat(self.types[new])
            for field in {**left, **right}:
                if not _same(left.get(field), right.get(field)):
                    self.add(path, "panel", name, field, operation, left.get(field), right.get(field))


def _declared(rule):
    """``{field: operation}`` as written in one ``Effect`` or in ``Tech.changes``."""
    if not isinstance(rule, Effect):
        return {field: (("add", n),) for field, n in dict(rule).items()}
    out = {}
    for verb in ("multiply", "add"):
        for field, n in getattr(rule, verb):
            out[field] = (*out.get(field, ()), (verb, n))
    for field in out.keys() & INTEGRAL:
        out[field] += (("round", "half_up"),)
    for k, n in rule.cost:
        out[f"cost.{k}"] = ("multiply", n), ("round", "half_up")
    return out


def _turns(rules, researched, steps):
    known = rules.types.keys() | {spec.group for spec in rules.types.values()}
    out = []
    for i, key in enumerate(researched):
        tech, earlier, later = rules.techs[key], researched[:i], researched[i + 1:]
        needed = [n for n in tech.requires if n in rules.techs]
        ages = [n for n in later if 0 < rules.techs[n].new_age <= tech.age]
        out.append(Turn(
            i + 1, key, key in earlier,
            sum(s.turn == i + 1 and s.status == CHANGED for s in steps),
            tuple(n for n in tech.groups if n not in known) if tech.changes else (),
            tuple(dict.fromkeys(n for n in (*needed, *ages) if n in later and n not in earlier)),
            tuple(n for n in needed if n not in researched)))
    return tuple(out)


def trace(rules, civ="", researched=()):
    """Every step of ``rules.profile(civ, researched)``. Refuses what the profile refuses."""
    researched = tuple(researched)
    recorder = _Recorder(rules, civ)
    result = rules.resolve(civ, researched, recorder)
    steps = tuple(recorder.steps)
    return Trace(rules.label, rules.fingerprint, civ, researched,
                 _turns(rules, researched, steps), steps, result)


def _tables(types, techs, rates, supplies):
    """Every comparable value. Unlike ``flat`` this includes the name inside a definition."""
    return ({("types", k): {"name": v.name, **flat(v)} for k, v in types.items()}
            | {("techs", k): {"name": v.name, **flat(v)} for k, v in techs.items()}
            | {("rates", k): {"rate": v} for k, v in rates.items()}
            | {("supplies", k): {"resource": kind, "amount": n} for k, (kind, n) in supplies.items()})


class _Differences(list):
    def __init__(self, part):
        super().__init__()
        self.part = part

    def expect(self, where, stated, actual):
        if not _same(stated, actual):
            self.append(dict(part=self.part, where=where, steps=stated, expected=actual))

    def tables(self, stated, actual):
        self.expect("definitions", sorted(stated), sorted(actual))
        for key in sorted(stated.keys() & actual.keys()):
            for field in {**stated[key], **actual[key]}:
                self.expect(".".join((*key, field)), stated[key].get(field), actual[key].get(field))


def replay(found, rules, result=None):
    """Values only: apply the steps to the base rules and compare with ``result``.

    ``result`` defaults to ``rules.profile``, native if that is switched on. Every step must
    also start from the value that the steps before it left. This says nothing about where a
    step claims to come from, and independent steps may trade places. See ``origins``.
    """
    out = _Differences("values")
    expect = out.expect
    expect("rules", found.fingerprint, rules.fingerprint)
    if out:
        return list(out)
    if result is None:
        result = rules.profile(found.civ, found.researched)
    now = _tables(rules.types, rules.techs, rules.rates, rules.supplies)
    lines, kinds = {}, {}
    switch, old, new, unseen = "", {}, {}, set()    # the latest change of kind, and what it must show
    for step in found.steps:
        where, name, field = f"step {step.order}", step.target, step.field
        if step.table != "panel" or field == "kind":
            expect(switch, [], sorted(unseen))
            unseen = set()
        if step.table == "lines":
            expect(where, step.before, lines.get(name))
            if step.after is not None:      # None: blocked, and nothing was there before
                lines[name] = step.after
        elif step.table == "panel" and field == "kind":
            expect(where, step.before, kinds.get(name, name))
            kinds[name] = step.after
            old, new = (now.get(("types", kind), {}) for kind in (step.before, step.after))
            switch, unseen = where, {f for f in {**old, **new}
                                     if f != "name" and not _same(old.get(f), new.get(f))}
        elif step.table == "panel":
            unseen.discard(field)
            expect(where, step.before, old.get(field))
            expect(where, step.after, new.get(field))
        else:
            row = now.get((step.table, name), {})
            expect(where, step.before, row.get(field))
            if field in row:
                row[field] = step.after
            else:
                expect(where, step.after, None)
    expect(switch, [], sorted(unseen))
    types, techs, rates, supplies, aliases, disabled = result
    out.tables(now, _tables(types, techs, rates, supplies))
    follow = _follow(rules, found.civ)
    try:
        ends = {name: follow(lines, name) for name in lines}
    except ValueError as exc:
        ends = {"": str(exc)}
    expect("lines", sorted(ends.items()), sorted(aliases.items()))
    expect("aliases", sorted(kinds.items()), sorted(aliases.items()))
    faction = rules.civilizations.get(found.civ)
    expect("disabled", sorted(faction.disabled) if faction else [], sorted(disabled))
    return list(out)


def origins(found, rules):
    """Sources only: compare every field of ``found`` with a new trace of the same input.

    This refuses another order, a gap, a wrong path, turn, operation, status or reason, and
    steps or turns that are missing or invented. ``found.result`` is left to ``shown``. The new
    trace comes from the same Python code, so an error in the recorder or in the rules themselves stays invisible here.
    """
    out = _Differences("sources")
    out.expect("rules", (found.label, found.fingerprint), (rules.label, rules.fingerprint))
    if out:
        return list(out)
    try:
        fresh = trace(rules, found.civ, found.researched)
    except (ValueError, KeyError) as exc:
        out.expect("input", (found.civ, found.researched), f"{type(exc).__name__}: {exc}")
        return list(out)
    for label, stated, actual in (("step", found.steps, fresh.steps), ("turn", found.turns, fresh.turns)):
        out.expect(f"{label}s", len(stated), len(actual))
        for i, (a, b) in enumerate(zip_longest(stated, actual), 1):
            if _same(a, b):
                continue
            if a is None or b is None:
                out.expect(f"{label} #{i}", a and a.row(), b and b.row())
            else:
                for f in fields(b):
                    out.expect(f"{label} #{i} {f.name}", getattr(a, f.name), getattr(b, f.name))
            if len(stated) != len(actual):
                break       # everything behind a missing or extra row is shifted
    return list(out)


def shown(found, rules, result=None):
    """Displayed values only: compare ``found.result`` with ``result``.

    ``final`` and ``report`` read ``found.result``. A ``Trace`` is frozen, but the dictionaries
    in it are not, so correct steps alone do not vouch for what is displayed.
    """
    if result is None:
        result = rules.profile(found.civ, found.researched)
    out = _Differences("shown")
    out.tables(_tables(*found.result[:4]), _tables(*result[:4]))
    out.expect("aliases", sorted(found.result[4].items()), sorted(result[4].items()))
    out.expect("disabled", sorted(found.result[5]), sorted(result[5]))
    return list(out)


def _unmatched(differences):
    """Whether ``origins`` refused the rules or the input, so that no profile was compared."""
    return any(row["part"] == "sources" and row["where"] in ("rules", "input") for row in differences)


def check(found, rules, result=None):
    """``origins``, ``replay`` and ``shown`` together. [] means that all three agree."""
    wrong = origins(found, rules)
    if _unmatched(wrong):
        return wrong        # there is no profile to compare with
    if result is None:
        result = rules.profile(found.civ, found.researched)
    return wrong + replay(found, rules, result) + shown(found, rules, result)


def report(found, rules, targets=(), fields=(), *, changed_only=False):
    """A JSON document. ``targets`` and ``fields`` select steps, ``check`` covers them all.

    A field name that nothing can have is refused. ``absent`` lists requested fields that
    exist elsewhere but not on this target, so they cannot be mistaken for zero. In ``check``,
    None marks a part that did not run because the rules or the input do not match.
    """
    for field in fields:
        _known(field)
    if targets:
        chosen = {s.order: s for name in targets for field in fields or ("",)
                  for s in found.history(name, field)}
        steps = [chosen[k] for k in sorted(chosen)]
    else:
        steps = [s for s in found.steps if not fields or any(_selects(f, s.field) for f in fields)]
    final = {name: found.final(name) for name in targets}
    differences = check(found, rules)
    parts = {row["part"]: False for row in differences}
    if _unmatched(differences):
        parts.update(values=None, shown=None)
    return dict(
        schema=SCHEMA, rules=dict(label=found.label, fingerprint=found.fingerprint),
        civ=found.civ, researched=list(found.researched), fields=list(fields),
        turns=[t.row() for t in found.turns],
        steps=[s.row() for s in steps if not changed_only or s.status != UNCHANGED],
        final={name: {k: v for k, v in row.items()
                      if not fields or any(_selects(f, k) for f in ("kind", *fields))}
               for name, row in final.items()},
        absent={name: [f for f in fields if not any(_selects(f, k) for k in row)]
                for name, row in final.items()},
        disabled=sorted(found.result[5]),
        check=dict(equal=not differences, differences=differences,
                   **{part: parts.get(part, True) for part in ("values", "shown", "sources")}),
        excluded=[dict(where=where, what=what) for where, what in EXCLUDED])


def text(document):
    lines = [f"{document['rules']['label']}  civ={document['civ'] or '-'}  "
             f"researched={','.join(document['researched']) or '-'}"]
    for turn in document["turns"]:
        notes = [f"{key}: {', '.join(turn[key])}" for key in ("unmatched", "premature", "absent")
                 if turn[key]]
        notes += ["repeated"] * turn["repeated"] + ["no change"] * (not turn["changed"])
        if notes:
            lines.append(f"  turn {turn['turn']} {turn['tech']}: {'; '.join(notes)}")
    for s in document["steps"]:
        rule = " ".join(f"{k}={v}" for k, v in s["operation"].items())
        notes = [] if s["status"] == CHANGED else [f"{s['status']}: {s['reason']}"]
        if s["table"] == "lines":
            notes.append(f"direct link, {s['target']} resolves to {s['resolved'] or 'nothing yet: cycle'}")
        state = f"  [{'; '.join(notes)}]" if notes else ""
        lines.append(f"{s['order']:4} turn {s['turn']}  {s['table']}.{s['target']}.{s['field']}: "
                     f"{s['before']} -> {s['after']}  ({rule})  {'.'.join(map(str, s['path']))}{state}")
    for name, values in document["final"].items():
        if document["fields"]:      # a requested zero or empty value is an answer
            shown = [f"{k}={v if v != '' else repr(v)}" for k, v in values.items()]
            shown += [f"{k}=(absent)" for k in document["absent"][name]]
        else:
            shown = [f"{k}={v}" for k, v in values.items() if v not in (0, "", ())]
        note = "" if document["fields"] else " (without zero and empty fields)"
        lines.append(f"final {name}{note}: {' '.join(shown)}")
    verdict = {True: "equal", False: "DIFFERENT", None: "not checked"}
    for part, label in (("values", "values against Rules.profile"),
                        ("shown", "shown result against Rules.profile"),
                        ("sources", "sources against a new trace")):
        lines.append(f"{label}: {verdict[document['check'][part]]}")
    lines += [f"  {d['part']} {d['where']}: steps {d['steps']!r}, expected {d['expected']!r}"
              for d in document["check"]["differences"]]
    lines.append("not included:")
    lines += [f"  {row['where']}: {row['what']}" for row in document["excluded"]]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m sim.provenance", description=__doc__.split("\n")[0])
    ap.add_argument("--rules", help="sim.rules.v1 file, default: the bundled reference")
    ap.add_argument("--civ", default="")
    ap.add_argument("--tech", default="", help="technologies in research order, comma separated")
    ap.add_argument("--target", action="append", default=[],
                    help="unit, building, technology or resource. Follows unit lines. Repeatable")
    ap.add_argument("--field", action="append", default=[], help="for example hp or cost. Repeatable")
    ap.add_argument("--changed-only", action="store_true", help="hide steps without effect")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        rules = Rules.load(args.rules)
        found = trace(rules, args.civ, [n.strip() for n in args.tech.split(",") if n.strip()])
        document = report(found, rules, args.target, args.field, changed_only=args.changed_only)
    except (OSError, ValueError, KeyError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) if args.json
          else text(document))
    return 0 if document["check"]["equal"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
