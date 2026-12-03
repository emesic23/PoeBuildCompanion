"""Subprocess that hosts Path of Building inside LuaJIT (via lupa).

Protocol: one JSON object per line on stdin, ``{"op": "<api name>", "args": {...}}``;
one JSON object per line back, ``{"ok": true, "result": ...}`` or ``{"ok": false, "error": "..."}``.
PoB prints progress to stdout, so the protocol uses a private copy of the original stdout
and everything else written to fd 1 goes to stderr.
"""
from __future__ import annotations

import os
import sys
import time
import zlib
from pathlib import Path

from lupa import luajit21

from .engine import DEFAULT_ENGINE_REF, ensure_engine

LUA_DIR = Path(__file__).with_name("lua")


def _inflate(data: bytes) -> bytes:
    try:
        return zlib.decompress(data, 47)  # 32 + 15: accept zlib or gzip headers
    except zlib.error:
        return b""


def _deflate(data: bytes) -> bytes:
    return zlib.compress(data, 9)


def start_runtime(engine_root: Path):
    src = engine_root / "src"
    os.chdir(src)
    lua = luajit21.LuaRuntime(encoding=None, unpack_returned_tuples=True)
    lua.execute(
        b"package.path = './?.lua;' .. ... .. '/runtime/lua/?.lua;' .. ... .. '/runtime/lua/?/init.lua;' .. package.path",
        str(engine_root).encode(),
    )
    host = lua.table_from({
        b"inflate": _inflate,
        b"deflate": _deflate,
        b"now_ms": lambda: int(time.monotonic() * 1000),
    })
    chunk = lua.eval(b"function(src, host) return assert(loadstring(src, '@advisor.lua'))(host) end")
    return lua, chunk((LUA_DIR / "advisor.lua").read_bytes(), host)


def main() -> None:
    engine_ref = os.environ.get("POECRAFT_POB_ENGINE_REF", DEFAULT_ENGINE_REF)
    proto_out = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    os.dup2(2, 1)  # PoB's chatter goes to stderr
    sys.stdout = sys.stderr
    try:
        _lua, api = start_runtime(ensure_engine(engine_ref))
    except Exception as exc:  # report startup failure on the protocol channel
        proto_out.write('{"ok": false, "error": %s}\n' % _json_str(f"startup failed: {exc}"))
        return
    proto_out.write('{"ok": true, "result": "ready"}\n')
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        import json

        try:
            req = json.loads(line)
            fn = api[req["op"].encode()]
            if fn is None:
                raise KeyError(f"unknown op {req['op']}")
            res = fn(json.dumps(req.get("args") or {}).encode())
            proto_out.write(res.decode("utf-8", errors="replace") + "\n")
        except Exception as exc:
            proto_out.write('{"ok": false, "error": %s}\n' % _json_str(repr(exc)))


def _json_str(s: str) -> str:
    import json

    return json.dumps(s)


if __name__ == "__main__":
    main()
