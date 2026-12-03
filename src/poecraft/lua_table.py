"""A tiny parser for the Lua table literals used in Path of Building's data files.

PoB ships its game data as generated Lua files such as::

    return {
        ["Life1"] = { type = "Prefix", "+(3-9) to maximum Life", level = 1, ... },
    }

and base item files made of statements like ``itemBases["Name"] = { ... }``.
We only need to read literal tables, strings, numbers and booleans, so a small
recursive-descent parser is enough and avoids depending on a Lua runtime.

Tables are returned as ``LuaTable``: a dict for keyed entries plus a list for
positional entries.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_TOKEN = re.compile(
    r"""
    (?P<ws>\s+|--\[\[.*?\]\]|--[^\n]*)
  | (?P<str>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')
  | (?P<num>-?(?:0x[0-9a-fA-F]+|\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+))
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<punct>[{}\[\]=,;])
    """,
    re.VERBOSE | re.DOTALL,
)

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'"}


@dataclass
class LuaTable:
    keyed: dict[Any, Any] = field(default_factory=dict)
    items: list[Any] = field(default_factory=list)

    def get(self, key: Any, default: Any = None) -> Any:
        return self.keyed.get(key, default)

    def __getitem__(self, key: Any) -> Any:
        return self.keyed[key]

    def __contains__(self, key: Any) -> bool:
        return key in self.keyed


class LuaParseError(ValueError):
    pass


def _unescape(s: str) -> str:
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            out.append(_ESCAPES.get(nxt, nxt))
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def tokenize(text: str) -> list[tuple[str, Any]]:
    tokens: list[tuple[str, Any]] = []
    pos = 0
    n = len(text)
    while pos < n:
        m = _TOKEN.match(text, pos)
        if not m:
            raise LuaParseError(f"unexpected character {text[pos]!r} at {pos}")
        pos = m.end()
        kind = m.lastgroup
        if kind == "ws":
            continue
        val = m.group(kind)
        if kind == "str":
            tokens.append(("str", _unescape(val[1:-1])))
        elif kind == "num":
            tokens.append(("num", int(val, 16) if "x" in val.lower() else (float(val) if any(c in val for c in ".eE") else int(val))))
        elif kind == "name":
            if val == "true":
                tokens.append(("val", True))
            elif val == "false":
                tokens.append(("val", False))
            elif val == "nil":
                tokens.append(("val", None))
            else:
                tokens.append(("name", val))
        else:
            tokens.append(("p", val))
    return tokens


class _Parser:
    def __init__(self, tokens: list[tuple[str, Any]]):
        self.t = tokens
        self.i = 0

    def peek(self, off: int = 0) -> tuple[str, Any]:
        j = self.i + off
        return self.t[j] if j < len(self.t) else ("eof", None)

    def expect(self, kind: str, val: Any = None) -> Any:
        k, v = self.peek()
        if k != kind or (val is not None and v != val):
            raise LuaParseError(f"expected {kind} {val!r}, got {k} {v!r} at token {self.i}")
        self.i += 1
        return v

    def value(self) -> Any:
        k, v = self.peek()
        if k == "p" and v == "{":
            return self.table()
        if k in ("str", "num", "val"):
            self.i += 1
            return v
        raise LuaParseError(f"unexpected token {k} {v!r} at {self.i}")

    def table(self) -> LuaTable:
        self.expect("p", "{")
        tbl = LuaTable()
        while True:
            k, v = self.peek()
            if k == "p" and v == "}":
                self.i += 1
                return tbl
            if k == "p" and v == "[":
                self.i += 1
                key = self.value()
                self.expect("p", "]")
                self.expect("p", "=")
                tbl.keyed[key] = self.value()
            elif k == "name" and self.peek(1) == ("p", "="):
                self.i += 2
                tbl.keyed[v] = self.value()
            else:
                tbl.items.append(self.value())
            k, v = self.peek()
            if k == "p" and v in (",", ";"):
                self.i += 1


def parse_return_table(text: str) -> LuaTable:
    """Parse a file of the form ``return { ... }`` (comments allowed)."""
    tokens = tokenize(text)
    p = _Parser(tokens)
    p.expect("name", "return")
    return p.table()


def parse_assignments(text: str, var: str) -> dict[str, LuaTable]:
    """Collect ``var["Key"] = { ... }`` statements, ignoring everything else."""
    out: dict[str, LuaTable] = {}
    for m in re.finditer(rf'^{re.escape(var)}\["((?:\\.|[^"\\])*)"\]\s*=\s*', text, re.MULTILINE):
        start = m.end()
        # Find the table's extent by tokenizing from here until braces balance.
        depth = 0
        toks: list[tuple[str, Any]] = []
        pos = start
        while True:
            tm = _TOKEN.match(text, pos)
            if not tm:
                raise LuaParseError(f"bad token at {pos}")
            pos = tm.end()
            kind = tm.lastgroup
            if kind == "ws":
                continue
            sub = tokenize(tm.group(0))
            toks.extend(sub)
            if kind == "punct" and tm.group(0) == "{":
                depth += 1
            elif kind == "punct" and tm.group(0) == "}":
                depth -= 1
                if depth == 0:
                    break
        out[_unescape(m.group(1))] = _Parser(toks).table()
    return out
