"""Download a pinned Path of Building release and prepare it to run under stock LuaJIT.

Path of Building (https://github.com/PathOfBuildingCommunity/PathOfBuilding, MIT licence)
ships its own LuaJIT build, which accepts two extensions that stock LuaJIT rejects:
compound assignment (``x += 1``, ``s ..= "a"``) and safe navigation (``a?.b``).
We rewrite those into plain Lua when we unpack the release, then check that every
file we will load compiles. The result is cached, so this runs once per PoB version.
"""
from __future__ import annotations

import io
import os
import re
import shutil
import urllib.request
import zipfile
from pathlib import Path

from ..gamedata import default_cache_dir

# Pinned release; bump after checking the fixture tests still pass.
DEFAULT_ENGINE_REF = os.environ.get("POECRAFT_POB_ENGINE_REF", "v2.69.0")
ZIP_URL = "https://github.com/PathOfBuildingCommunity/PathOfBuilding/archive/refs/tags/{ref}.zip"
PATCH_VERSION = "3"  # bump when patch_lua_source changes, to re-unpack caches
_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")

_COMPOUND = re.compile(
    r"^(?P<indent>[ \t]*)(?P<target>[A-Za-z_][\w.]*(?:\[[^\]\n]+\])*(?:\.[A-Za-z_]\w*)*)"
    r"[ \t]*(?P<op>\.\.|\+|-|\*|/|%|\^)=[ \t]*(?P<expr>.*)$"
)


def _split_comment(line: str) -> tuple[str, str]:
    """Split a Lua line into code and a trailing ``--`` comment, ignoring ``--`` inside strings."""
    quote = None
    i = 0
    while i < len(line):
        c = line[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif line.startswith("--", i):
            return line[:i].rstrip(), " " + line[i:]
        i += 1
    return line.rstrip(), ""


def _replace_outside_strings(code: str, old: str, new: str) -> str:
    out, quote, i = [], None, 0
    while i < len(code):
        c = code[i]
        if quote:
            out.append(c)
            if c == "\\" and i + 1 < len(code):
                out.append(code[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c in "\"'":
            quote = c
        elif code.startswith("--", i):
            out.append(code[i:])
            break
        elif code.startswith(old, i):
            out.append(new)
            i += len(old)
            continue
        out.append(c)
        i += 1
    return "".join(out)


def patch_lua_source(text: str) -> str:
    """Rewrite PoB's LuaJIT syntax extensions into standard Lua 5.1."""
    lines = []
    for line in text.split("\n"):
        if "=" in line:
            m = _COMPOUND.match(line)
            if m and not m.group("expr").startswith("="):
                expr, comment = _split_comment(m.group("expr"))
                t = m.group("target")
                line = f"{m.group('indent')}{t} = {t} {m.group('op')} ({expr}){comment}"
        if "?." in line:
            # Safe navigation: drop the nil check (``a?.b`` -> ``a.b``, ``a?.:m()`` -> ``a:m()``).
            line = _replace_outside_strings(line, "?.:", ":")
            line = _replace_outside_strings(line, "?.[", "[")
            line = _replace_outside_strings(line, "?.", ".")
        lines.append(line)
    return "\n".join(lines)


def engine_dir(ref: str = DEFAULT_ENGINE_REF, cache_dir: Path | None = None) -> Path:
    return (cache_dir or default_cache_dir()) / "pob-engine" / f"{ref}-p{PATCH_VERSION}"


def ensure_engine(ref: str = DEFAULT_ENGINE_REF, cache_dir: Path | None = None, *, source_zip: Path | None = None) -> Path:
    """Return the root of a ready-to-run PoB checkout (containing ``src/`` and ``runtime/lua``)."""
    root = engine_dir(ref, cache_dir)
    if (root / ".ready").exists():
        return root
    if root.exists():
        shutil.rmtree(root)
    tmp = root.with_name(root.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)

    if source_zip:
        data = Path(source_zip).read_bytes()
    else:
        req = urllib.request.Request(ZIP_URL.format(ref=ref), headers={"User-Agent": "poecraft/0.1"})
        with urllib.request.urlopen(req, timeout=300) as resp:
            data = resp.read()

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in zf.infolist():
            parts = info.filename.split("/", 1)
            if len(parts) < 2 or info.is_dir():
                continue
            rel = parts[1]
            if not (rel.startswith("src/") or rel.startswith("runtime/lua/") or rel == "manifest.xml"):
                continue
            if rel.startswith("src/Export/"):
                continue  # data-export tooling, never loaded
            if rel.startswith("src/TreeData/") and rel.lower().endswith(_IMAGE_EXTS):
                continue  # passive tree artwork (~580 MB), not needed without a screen
            dest = tmp / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            payload = zf.read(info)
            if rel.endswith(".lua"):
                payload = patch_lua_source(payload.decode("utf-8", errors="surrogateescape")).encode(
                    "utf-8", errors="surrogateescape")
            dest.write_bytes(payload)

    bad = check_compiles(tmp)
    if bad:
        raise RuntimeError("PoB files still fail to compile after patching: " + "; ".join(bad[:5]))
    (tmp / ".ready").write_text(ref)
    tmp.rename(root)
    return root


def check_compiles(root: Path) -> list[str]:
    """Compile every Lua file with LuaJIT (without running it); return the failures."""
    from lupa import luajit21

    lua = luajit21.LuaRuntime(encoding=None)
    loader = lua.eval("function(src, name) local f, err = loadstring(src, name) return err end")
    bad = []
    for path in sorted((root / "src").rglob("*.lua")):
        err = loader(path.read_bytes(), str(path.relative_to(root)).encode())
        if err:
            bad.append(err.decode(errors="replace"))
    return bad
