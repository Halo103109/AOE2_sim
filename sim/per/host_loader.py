"""Read the active PER branch from an explicitly scoped, read-only package.

Unlike language.parse, this layer preserves unknown commands for analysis. It
never resolves a dependency through the filesystem directly or executes a rule.
A rule number is the zero-based offset in the *expanded* active rule stream.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from types import MappingProxyType
from typing import Mapping, Protocol

from .language import ScriptError

MAX_INPUT = 32 * 1024 * 1024
MAX_FILES = 256
MAX_TOKENS = 3_000_000
MAX_DEPTH = 48
MAX_RULES = 10_000

_TOKEN = re.compile(r'[^\S\n]+|;[^\n]*|"(?:[^"\n])*"|[()]|[^"\s;()]+')
# Physical lines only. str.splitlines() also breaks at form feeds, U+2028 and
# others, which would end a comment early and run the text after it.
_LINE = re.compile(r"\r\n|\r|\n")
_PATH = re.compile(r'^[^/\\:\x00-\x1f]+$')
_IF = {"#load-if-defined", "#load-if-not-defined"}
_LOGIC = {"and", "or", "not", "nand", "nor", "xor", "xnor"}


class Source(Protocol):
    def resolve(self, key: str) -> str: ...
    def read(self, key: str) -> bytes: ...


@dataclass(frozen=True, slots=True)
class Location:
    path: str
    line: int

    def __str__(self):
        return f"{self.path}:{self.line}"


@dataclass(frozen=True, slots=True)
class Instruction:
    facts: tuple[tuple, ...]
    actions: tuple[tuple, ...]
    location: Location


@dataclass(frozen=True, slots=True)
class Script:
    entry: str
    rules: tuple[Instruction, ...]
    symbols: Mapping[str, str]
    defines: frozenset[str]
    includes: Mapping[str, str]
    files: Mapping[str, str]
    replacements: tuple[str, ...]
    directives: int
    digest: str

    def __deepcopy__(self, memo):
        return self

    def resolve(self, token: str) -> str:
        seen = set()
        while token in self.symbols:
            if token in seen or len(seen) >= 128:
                raise ScriptError(f"invalid constant chain at {token!r}")
            seen.add(token)
            token = self.symbols[token]
        return token

    def operations(self):
        def visit(expr, side):
            if expr[0] in _LOGIC:
                for arg in expr[1:]:
                    yield from visit(arg, side)
            else:
                yield side, expr
        for pc, rule in enumerate(self.rules):
            for side, seq in (("fact", rule.facts), ("action", rule.actions)):
                for expr in seq:
                    for mode, node in visit(expr, side):
                        yield pc, mode, node

    def summary(self):
        counts = Counter(f"{side}:{row[0]}" for _, side, row in self.operations())
        return dict(entry=self.entry, digest=self.digest, files=dict(self.files),
                    defines=sorted(self.defines), rules=len(self.rules),
                    directives=self.directives, constants=len(self.symbols),
                    redefinitions=len(self.replacements), xs=list(self.includes),
                    operations=dict(sorted(counts.items())))


def _expr(row, where, *, fact):
    if not isinstance(row, tuple) or not row or not isinstance(row[0], str):
        raise ScriptError(f"{where}: malformed expression")
    name = row[0]
    if name in _LOGIC:
        if not fact or len(row) != (2 if name == "not" else 3):
            raise ScriptError(f"{where}: bad {name} operands")
        for child in row[1:]:
            _expr(child, where, fact=True)
    elif not all(isinstance(a, str) for a in row):
        raise ScriptError(f"{where}: unexpected nested expression {name}")


def _relative(value: str, suffix: str, where):
    if not (isinstance(value, str) and value.startswith('"') and value.endswith('"')):
        raise ScriptError(f"{where}: expected quoted dependency")
    key = value[1:-1].replace("\\", "/")
    if any(not _PATH.fullmatch(p) or p in (".", "..") or p.endswith((" ", "."))
           for p in key.split("/")):
        raise ScriptError(f"{where}: unsafe dependency")
    if not key.lower().endswith(suffix):
        key += suffix
    return key


def _tokens(line, where):
    pos = 0
    while pos < len(line):
        match = _TOKEN.match(line, pos)
        if not match:
            raise ScriptError(f"{where}: unterminated string")
        pos = match.end()
        part = match.group()
        if part.startswith(";"):
            break
        if part.isspace():
            continue
        if len(part) > 8192:
            raise ScriptError(f"{where}: oversized token")
        yield part if part.startswith('"') else part.lower()


class _Loader:
    def __init__(self, source, defines, per_root, xs_root):
        self.source = source
        self.defines = frozenset(x.lower() for x in defines)
        self.roots = per_root.strip("/"), xs_root.strip("/")
        self.symbols, self.hashes, self.includes = {}, {}, {}
        self.rules, self.replaced, self.chain = [], [], []
        self.used = self.reads = self.tokens = self.directives = 0

    def read(self, key):
        self.reads += 1
        if self.reads > MAX_FILES:
            raise ScriptError("PER dependency count exceeded")
        data = self.source.read(key)
        self.used += len(data)
        if self.used > MAX_INPUT:
            raise ScriptError("PER dependency byte limit exceeded")
        digest = sha256(data).hexdigest()
        if self.hashes.setdefault(key, digest) != digest:
            raise ScriptError(f"source changed while loading {key}")
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise ScriptError(f"{key}: invalid UTF-8") from error

    def visit(self, path):
        if path in self.chain or len(self.chain) >= MAX_DEPTH:
            raise ScriptError("PER dependency depth or cycle: " + " -> ".join([*self.chain, path]))
        self.chain.append(path)
        stack, directives = [], []
        active = True
        for number, line in enumerate(_LINE.split(self.read(path)), 1):
            where = Location(path, number)
            # A disabled branch can contain broken sample rules and unloaded files.
            # Its nested directives must still balance.
            if line.lstrip().startswith("#"):
                parts = list(_tokens(line, where))
                op = parts[0]
                self.directives += 1
                if op in _IF and len(parts) == 2 and len(directives) < MAX_DEPTH:
                    key = parts[1]
                    selected = key in self.defines or key in self.symbols
                    if op == "#load-if-not-defined":
                        selected = not selected
                    directives.append((active, selected, False))
                    active = active and selected
                elif op == "#else" and len(parts) == 1 and directives and not directives[-1][2]:
                    parent, selected, _ = directives[-1]
                    directives[-1] = (parent, selected, True)
                    active = parent and not selected
                elif op == "#end-if" and len(parts) == 1 and directives:
                    active, _, _ = directives.pop()
                else:
                    raise ScriptError(f"{where}: unsupported or unmatched directive {op}")
                continue
            if not active:
                continue
            for token in _tokens(line, where):
                self.tokens += 1
                if self.tokens > MAX_TOKENS:
                    raise ScriptError("PER token limit exceeded")
                if token == "(":
                    if len(stack) >= MAX_DEPTH:
                        raise ScriptError(f"{where}: nesting limit exceeded")
                    stack.append((where, []))
                elif token == ")":
                    if not stack or not stack[-1][1]:
                        raise ScriptError(f"{where}: unexpected closing parenthesis")
                    start, words = stack.pop()
                    if stack:
                        stack[-1][1].append(tuple(words))
                    else:
                        self.form(tuple(words), start)
                elif stack:
                    stack[-1][1].append(token)
                else:
                    raise ScriptError(f"{where}: unexpected bare token")
        if directives or stack:
            raise ScriptError(f"{path}: unterminated conditional or form")
        self.chain.pop()

    def form(self, row, loc):
        op = row[0]
        if op == "defconst" and len(row) == 3 and all(isinstance(x, str) for x in row):
            name, value = row[1:]
            if name.startswith('"') or name in {"=>", "#else", "#end-if"} or re.fullmatch(r"[+-]?\d+", name):
                raise ScriptError(f"{loc}: invalid constant")
            if name in self.symbols:
                self.replaced.append(name)
            self.symbols[name] = value
        elif op in ("load", "include") and len(row) == 2:
            index = int(op == "include")
            path = _relative(row[1], (".per", ".xs")[index], loc)
            root = self.roots[index]
            name = f"{root}/{path}" if root else path
            try:
                key = self.source.resolve(name)
            except FileNotFoundError as error:
                raise ScriptError(f"{loc}: missing dependency {name}") from error
            if op == "load":
                self.visit(key)
            elif key not in self.includes:
                self.includes[key] = self.read(key)
        elif op == "defrule" and row.count("=>") == 1:
            sep = row.index("=>")
            facts, actions = row[1:sep], row[sep+1:]
            if not facts or not actions or len(self.rules) >= MAX_RULES:
                raise ScriptError(f"{loc}: incomplete rule or rule limit exceeded")
            for item in facts:
                _expr(item, loc, fact=True)
            for item in actions:
                _expr(item, loc, fact=False)
            self.rules.append(Instruction(facts, actions, loc))
        else:
            raise ScriptError(f"{loc}: malformed or unsupported top-level form {op!r}")


def load(source: Source, entry: str, *, defines=(), per_root="", xs_root="") -> Script:
    """Expand with explicit scenario defines and roots relative to one package."""
    if isinstance(defines, str) or not isinstance(entry, str) or not entry.strip():
        raise ScriptError("use an entry key and an iterable of scenario defines")
    defines = tuple(defines)
    if any(not isinstance(x, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', x)
           for x in defines):
        raise ScriptError("invalid scenario define")
    for root in (per_root, xs_root):
        if not isinstance(root, str) or root and any(
                not _PATH.fullmatch(p) or p in (".", "..") or p.endswith((" ", "."))
                for p in root.split("/")):
            raise ScriptError("unsafe dependency root")
    state = _Loader(source, defines, per_root, xs_root)
    start = source.resolve(entry)
    state.visit(start)
    if not state.rules:
        raise ScriptError(f"{start}: no active PER rules")
    digest = sha256(json.dumps([start, state.roots, sorted(state.defines), state.hashes],
                               sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return Script(start, tuple(state.rules), MappingProxyType(state.symbols), state.defines,
                  MappingProxyType(state.includes), MappingProxyType(state.hashes),
                  tuple(state.replaced), state.directives, digest)
