"""Bounded expression grammar for locally supplied AI XS helper functions.

This module constructs immutable data only. There are no Python imports from
the package, dynamic evaluation, game callbacks or filesystem primitives.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from types import MappingProxyType

from .language import ScriptError

_TYPES = {"int", "float", "bool", "string"}
_ID = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]*")
_WORD = re.compile(r'\s+|//[^\n]*|/\*[\s\S]*?\*/|"[^"\n]*"|[A-Za-z_]\w*|\d+(?:\.\d*)?'
                   r'|==|!=|<=|>=|&&|\|\||[{}();,!<>=+*/%-]')
_OPS = {"||": 1, "&&": 2, "==": 3, "!=": 3, "<=": 4, "<": 4, ">=": 4,
        ">": 4, "+": 5, "-": 5, "*": 6, "/": 6, "%": 6}


@dataclass(frozen=True, slots=True)
class Library:
    globals: tuple
    functions: MappingProxyType

    def __deepcopy__(self, memo):
        return self


def _scan(source, name):
    at, line = 0, 1
    while at < len(source):
        tok = _WORD.match(source, at)
        if not tok:
            raise ScriptError(f"{name}:{line}: unsupported XS token")
        word = tok[0]
        if word == "/" and source.startswith("/*", at):
            raise ScriptError(f"{name}:{line}: unterminated XS comment")
        if not (word.isspace() or word.startswith(("//", "/*"))):
            if len(word) > 4096:
                raise ScriptError(f"{name}:{line}: oversized XS token")
            yield word, line
        line += word.count("\n")
        at = tok.end()
    yield "", line


class _Parser:
    def __init__(self, name, text, remaining):
        self.name = name
        self.stream = _scan(text, name)
        self.left = remaining
        self.step()

    def error(self, message):
        raise ScriptError(f"{self.name}:{self.line}: {message}")

    def step(self):
        self.token, self.line = next(self.stream)
        self.left -= 1
        if self.left < 0:
            self.error("XS token limit exceeded")

    def take(self, token):
        if self.token == token:
            self.step()
            return True
        return False

    def require(self, token):
        if not self.take(token):
            self.error(f"expected {token!r} in XS")

    def identifier(self):
        name = self.token
        if not _ID.fullmatch(name):
            self.error("expected XS identifier")
        self.step()
        return name

    def expr(self, prec=1, depth=0):
        if depth >= 64:
            self.error("XS expression too deep")
        op = self.token
        if self.take("("):
            node = self.expr(depth=depth+1)
            self.require(")")
        elif op in ("!", "-", "+"):
            self.step()
            node = ("unary", op, self.expr(7, depth+1))
        elif op.startswith('"'):
            self.step()
            node = ("value", op[1:-1])
        elif op.lower() in ("true", "false"):
            self.step()
            node = ("value", op.lower() == "true")
        elif op[:1].isdigit():
            if len(op) > 32:
                self.error("oversized XS number")
            self.step()
            node = ("value", float(op) if "." in op else int(op))
        else:
            name = self.identifier()
            if self.take("("):
                args = []
                if not self.take(")"):
                    while True:
                        args.append(self.expr(depth=depth+1))
                        if self.take(")"):
                            break
                        self.require(",")
                node = ("call", name, tuple(args))
            else:
                node = ("get", name)
        while _OPS.get(self.token, 0) >= prec:
            op = self.token
            self.step()
            depth += 1
            if depth >= 64:
                self.error("XS expression too deep")
            node = ("binary", op, node, self.expr(_OPS[op]+1, depth))
        return node

    def variable(self, kind, name, constant=False):
        value = self.expr() if self.take("=") else None
        if constant and not value:
            self.error("XS constant without a value")
        return ("declare", kind, name, value, constant)

    def statement(self, depth=0):
        if depth >= 48:
            self.error("XS statement nesting limit exceeded")
        if self.take("{"):
            rows = []
            while not self.take("}"):
                rows.append(self.statement(depth+1))
            return ("block", tuple(rows))
        token = self.token
        if token in ("if", "while"):
            self.step()
            self.require("(")
            test = self.expr()
            self.require(")")
            yes = self.statement(depth+1)
            no = self.statement(depth+1) if token == "if" and self.take("else") else None
            return token, test, yes, no
        if self.take("return"):
            row = ("return", self.expr() if self.token != ";" else None)
        elif self.token in _TYPES or self.token == "const":
            constant = self.take("const")
            kind = self.identifier()
            if kind not in _TYPES:
                self.error("unsupported local type")
            row = self.variable(kind, self.identifier(), constant)
        else:
            left = self.expr()
            if left[0] == "get" and self.take("="):
                row = ("set", left[1], self.expr())
            elif left[0] == "call":
                row = ("execute", left)
            else:
                self.error("unsupported XS statement")
        self.require(";")
        return row

    def parse(self, values, functions, declared):
        while self.token:
            self.take("extern")
            constant = self.take("const")
            kind = self.identifier()
            if kind not in _TYPES and kind != "void":
                self.error(f"unsupported XS declaration {kind}")
            name = self.identifier()
            if name in declared:
                self.error(f"duplicate XS declaration {name}")
            declared.add(name)
            if self.take("("):
                args = []
                if constant:
                    self.error("invalid XS function declaration")
                if not self.take(")"):
                    while True:
                        arg = self.identifier()
                        if arg not in _TYPES:
                            self.error("invalid XS parameter type")
                        key = self.identifier()
                        if any(a[2] == key for a in args):
                            self.error("duplicate XS argument")
                        args.append(self.variable(arg, key))
                        if self.take(")"):
                            break
                        self.require(",")
                if self.token != "{":
                    self.error("expected XS function body")
                functions[name] = (kind, tuple(args), self.statement())
            else:
                if kind == "void":
                    self.error("invalid XS global")
                values.append(self.variable(kind, name, constant))
                self.require(";")


def compile_xs(sources):
    """Parse include payloads in PER load order. Reject unsupported syntax."""
    values, functions, declared = [], {}, set()
    left = 500_000
    for name, text in sources.items():
        parser = _Parser(name, text, left)
        parser.parse(values, functions, declared)
        left = parser.left
    return Library(tuple(values), MappingProxyType(functions))
