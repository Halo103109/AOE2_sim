"""A small declarative PER reader. No imports, preprocessing, jumps or code evaluation."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re


def public_operation(token):
    """Only an ASCII PER operation identifier may appear in a public diagnosis."""
    if token == "":
        return ""
    if isinstance(token, str) and len(token) <= 128 and re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", token):
        return token
    return "invalid-operation"


class ScriptError(ValueError):
    """Rejected source or unsupported operation. No partial execution on load failure.

    The attributes repeat the diagnosis without source text or paths. The VM
    fills in the expanded rule, the operation and the XS calls of a lost scan.
    """

    def __init__(self, message="", *, kind="runtime", reason=""):
        super().__init__(message)
        self.kind, self.reason = kind, reason
        self.rule, self.operation, self.xs_calls = None, "", 0


@dataclass(frozen=True, slots=True)
class Rule:
    facts: tuple[tuple, ...]
    actions: tuple[tuple, ...]


@dataclass(frozen=True, slots=True)
class Program:
    rules: tuple[Rule, ...]
    operations: frozenset[str]
    objects: frozenset[tuple[str, str]]
    numbers: frozenset[str]
    digest: str


# Each signature describes required arguments. cmp and math each consume two tokens.
FACTS = {
    "true": "", "false": "", "goal": "goal int", "up-compare-goal": "goal cmp",
    "strategic-number": "sn cmp", "current-age": "cmp", "game-time": "cmp",
    "food-amount": "cmp", "wood-amount": "cmp", "gold-amount": "cmp", "stone-amount": "cmp",
    "military-population": "cmp", "civilian-population": "cmp", "population": "cmp",
    "population-headroom": "cmp", "housing-headroom": "cmp", "timer-triggered": "timer",
    "unit-type-count": "unit cmp", "unit-type-count-total": "unit cmp",
    "building-type-count": "building cmp", "building-type-count-total": "building cmp",
    "can-build": "building", "can-train": "unit", "can-research": "tech", "research-completed": "tech",
    "player-number": "player", "player-in-game": "player", "player-computer": "player",
    "civ-selected": "civilization",
    "stance-toward": "player relation", "players-stance": "player relation",
    "players-unit-type-count": "player unit cmp", "town-under-attack": "",
    "up-point-explored": "point visible", "taunt-detected": "player positive",
    "players-tribute-memory": "player resource cmp",
}
ACTIONS = {
    "do-nothing": "", "disable-self": "", "set-goal": "goal int", "up-modify-goal": "goal math",
    "set-strategic-number": "sn int", "up-modify-sn": "sn math",
    "up-get-fact": "fact parameter goal", "enable-timer": "timer positive", "disable-timer": "timer",
    "train": "unit", "build": "building", "research": "tech", "attack-now": "",
    "up-get-threat-data": "goal goal goal goal", "up-get-point": "location point",
    "up-get-point-distance": "point point goal", "up-lerp-tiles": "point point const int",
    "up-bound-point": "point point", "up-full-reset-search": "",
    "up-reset-search": "bit bit bit bit", "up-reset-filters": "",
    "up-find-local": "const object const positive", "up-find-remote": "const object const positive",
    "up-get-search-state": "state", "up-set-target-object": "side const index",
    "up-set-target-point": "point", "up-filter-distance": "const radius const radius",
    "up-clean-search": "side field sort", "up-remove-objects": "side field cmp",
    "up-target-point": "point motion unchanged stance", "up-target-objects": "bit default unchanged stance",
    "up-find-player-flare": "player point", "up-send-flare": "point", "taunt": "positive",
    "chat-to-player": "player text", "acknowledge-taunt": "player positive",
    "clear-tribute-memory": "player resource", "up-log-data": "zero text goalref goal",
}
AGES = {"dark-age": 0, "feudal-age": 1, "castle-age": 2, "imperial-age": 3}
PLAYERS = frozenset(("target-player", "focus-player", "my-player-number"))
LITERALS = {
    "const": {"c:": "c:"}, "goalref": {"g:": "g:"},
    "relation": {s: s for s in ("ally", "enemy", "neutral")},
    "resource": {s: s for s in ("food", "wood", "gold", "stone")},
    "location": {"9": "self", "position-self": "self", "12": "object", "position-object": "object"},
    "side": {"1": "local", "2": "remote", "search-local": "local", "search-remote": "remote"},
    "field": {"-1": "index", "object-data-index": "index", "object-data-distance": "distance",
              "44": "distance", "10": "hp", "object-data-hitpoints": "hp",
              "5": "activity", "object-data-action": "activity"},
    "sort": {"1": "ascending", "2": "descending", "search-order-asc": "ascending",
             "search-order-desc": "descending"},
    "motion": {"0": "move", "1": "move", "2": "assault", "5": "idle", "19": "assault",
               "action-default": "move", "action-move": "move", "action-patrol": "assault",
               "action-stop": "idle", "action-attack-move": "assault"},
    "unchanged": {"-1": -1, "formation-unchanged": -1}, "default": {"0": 0, "action-default": 0},
    "stance": {"-1": -1, "0": 0, "stance-unchanged": -1, "stance-aggressive": 0},
}
RANGES = {
    "goal": (1, 16000), "state": (1, 15997), "point": (1, 15999), "timer": (1, 65535),
    "positive": (1, 2**31 - 1), "int": (-2**31, 2**31 - 1), "index": (0, 239),
    "radius": (-1, 32767), "bit": (0, 1), "zero": (0, 0),
}
TOKEN = re.compile(r'\s+|;[^\r\n]*|"(?:[^"\\\r\n]|\\["\\])*"|[()]|[^\s();"]+')
SYMBOL = re.compile(r"[a-z_][a-z0-9_-]*|-?[0-9]+")
COMPARE = {"==", "!=", ">", "<", ">=", "<="}


def number(token, kind="int"):
    if not isinstance(token, str) or len(token) > 11 or not re.fullmatch("-?[0-9]+", token):
        raise ScriptError(f"integer required for {kind}")
    value = int(token)
    lo, hi = RANGES[kind]
    if not lo <= value <= hi:
        raise ScriptError(f"outside {kind} range")
    return value


def _forms(text):
    stack = [[]]
    pos = 0
    for m in TOKEN.finditer(text):
        if pos != m.start():
            raise ScriptError("invalid token or unterminated string")
        pos = m.end()
        token = m.group()
        if token.startswith(";") or token.isspace():
            continue
        if token == "(":
            if len(stack) >= 64:
                raise ScriptError("excess nesting")
            stack.append([])
        elif token == ")":
            if len(stack) < 2 or not stack[-1]:
                raise ScriptError("unexpected ')' or empty expression")
            row = tuple(stack.pop())
            stack[-1].append(row)
        elif len(stack) == 1:
            raise ScriptError("bare tokens and preprocessor directives are unsupported")
        else:
            stack[-1].append(token if token.startswith('"') else token.lower())
    if len(stack) != 1 or pos != len(text):
        raise ScriptError("unterminated input")
    return stack[0]


class _Reader:
    def __init__(self):
        self.constants = {}
        self.objects, self.sns, self.ops = set(), set(), set()

    def arg(self, kind, x):
        if kind in RANGES:
            return number(x, kind)
        if kind == "player":
            return x if x in PLAYERS else number(x, "positive")
        if kind == "civilization" and SYMBOL.fullmatch(x):
            return x
        if kind in ("object", "unit", "building", "tech"):
            if not SYMBOL.fullmatch(x):
                raise ScriptError(f"invalid {kind} identifier")
            self.objects.add((kind, x))
            return x
        if kind == "sn":
            if not re.fullmatch(r"sn-[a-z0-9-]+", x):
                raise ScriptError("expected a named strategic number")
            self.sns.add(x)
            return x
        if kind == "text" and x.startswith('"'):
            return x[1:-1].replace('\\"', '"').replace('\\\\', '\\')
        if kind == "fact" and x in ("0", "28"):
            return int(x)
        if kind in LITERALS and x in LITERALS[kind]:
            return LITERALS[kind][x]
        raise ScriptError(f"unsupported {kind} operand")

    def clause(self, row, action):
        if not isinstance(row, tuple) or not isinstance(row[0], str):
            raise ScriptError("expected an instruction")
        op, *args = row
        self.ops.add(op)
        if not action and op in ("not", "and", "or"):
            if len(args) != (1 if op == "not" else 2):
                raise ScriptError(f"wrong arity for {op}")
            return (op, *(self.clause(x, False) for x in args))
        signature = (ACTIONS if action else FACTS).get(op)
        if signature is None or any(not isinstance(x, str) for x in args):
            raise ScriptError(f"unsupported {'action' if action else 'condition'} {op}")
        args = [self.constants.get(x, x) for x in args]
        values = []
        for kind in signature.split():
            if not args:
                raise ScriptError(f"missing argument to {op}")
            x = args.pop(0)
            if kind in ("math", "cmp", "visible"):
                mode, sep, operator = x.partition(":")
                if not sep:
                    mode, operator = "c", x
                valid = {"=", "+", "-"} if kind == "math" else COMPARE
                if mode not in ("c", "s", "g") or operator not in valid or not args:
                    raise ScriptError(f"unsupported operator for {op}")
                raw = args.pop(0)
                if op == "current-age" and mode == "c" and raw in AGES:
                    value = AGES[raw]
                elif op == "up-remove-objects" and mode == "c" and raw == "actionid-build":
                    value = 602
                else:
                    value = self.arg({"c": "int", "g": "goal", "s": "sn"}[mode], raw)
                if kind == "visible" and (mode, operator, value) != ("c", "==", 15):
                    raise ScriptError("only current point visibility (== 15) is supported")
                values.append((mode, operator, value))
            else:
                if kind == "parameter":
                    kind = "zero" if values[0] == 0 else "building"
                values.append(self.arg(kind, x))
        if args:
            raise ScriptError(f"extra arguments to {op}")
        if op == "up-clean-search" and values[1] not in ("distance", "hp"):
            raise ScriptError("only distance and hitpoint sorts are supported")
        if op == "up-remove-objects" and values[1] == "activity" and values[2] not in (
                ("c", "==", 602), ("c", "!=", 602)):
            raise ScriptError("only the observed construction activity can be compared")
        return (op, *values)

    def compile(self, text, digest):
        rules = []
        for form in _forms(text):
            if form[0] == "defconst":
                if (len(form) != 3 or not all(isinstance(t, str) for t in form)
                        or not re.fullmatch("[a-z_][a-z0-9_-]*", form[1]) or form[1] in self.constants
                        or form[2] == form[1]):
                    raise ScriptError("invalid or duplicate constant")
                self.constants[form[1]] = self.constants.get(form[2], form[2])
                continue
            if form[0] != "defrule" or form.count("=>") != 1:
                raise ScriptError("only defrule and scalar defconst are accepted")
            split = form.index("=>")
            if split == 1 or split == len(form) - 1:
                raise ScriptError("both rule sides must be nonempty")
            try:
                facts = tuple(self.clause(row, False) for row in form[1:split])
                actions = tuple(self.clause(row, True) for row in form[split+1:])
            except ScriptError as error:
                raise ScriptError(f"rule {len(rules) + 1}: {error}") from error
            rules.append(Rule(facts, actions))
        if not rules:
            raise ScriptError("no rules")
        return Program(tuple(rules), frozenset(self.ops), frozenset(self.objects), frozenset(self.sns), digest)


def parse(source: str | bytes) -> Program:
    """Compile a standalone, UTF-8 PER subset. No other script or file is loaded."""
    raw = source.encode("utf-8") if isinstance(source, str) else source
    if not isinstance(raw, bytes):
        raise TypeError("expected str or bytes")
    return _Reader().compile(raw.decode("utf-8-sig"), sha256(raw).hexdigest())


def load(path) -> Program:
    return parse(Path(path).read_bytes())
