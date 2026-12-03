"""Market prices from poe.ninja, cached as a JSON snapshot.

poe.ninja supports its economy endpoints for third-party use, asks for a
descriptive User-Agent, and caches responses for about five minutes. We fetch
each overview at most once per 15 minutes.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

NINJA = "https://poe.ninja/poe1/api/economy"
USER_AGENT = "poecraft/0.1 (personal crafting planner)"
MAX_AGE_S = 15 * 60


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def current_league() -> str:
    return _get(f"{NINJA}/leagues")[0]["id"]


def fetch_exchange(league: str, kind: str) -> dict[str, float]:
    """Currency-exchange prices in chaos for one category (Currency, Essence, Fossil, ...)."""
    j = _get(f"{NINJA}/exchange/current/overview?league={urllib.parse.quote(league)}&type={kind}")
    names = {i["id"]: i["name"] for i in j.get("items", [])}
    names.update({i["id"]: i["name"] for i in j.get("core", {}).get("items", [])})
    return {names.get(line["id"], line["id"]): float(line["primaryValue"]) for line in j.get("lines", [])}


def fetch_stash(league: str, kind: str) -> dict[str, float]:
    """Stash-listing prices in chaos for one item overview (Beast, ...), keyed by name."""
    j = _get(f"{NINJA}/stash/current/item/overview?league={urllib.parse.quote(league)}&type={kind}")
    return {line["name"]: float(line["chaosValue"]) for line in j.get("lines", [])}


def fetch_bases(league: str) -> dict[str, float]:
    """Base type prices keyed "Name|ilvl|influence" (influence lowercased, '' for none)."""
    j = _get(f"{NINJA}/stash/current/item/overview?league={urllib.parse.quote(league)}&type=BaseType")
    out = {}
    for line in j.get("lines", []):
        infl = (line.get("variant") or "").lower()
        out[f"{line['name']}|{line.get('levelRequired', 0)}|{infl}"] = float(line["chaosValue"])
    return out


def fetch_snapshot(league: str | None = None) -> dict:
    league = league or current_league()
    currency: dict[str, float] = {}
    for kind in ("Currency", "Essence", "Fossil", "Resonator"):
        currency.update(fetch_exchange(league, kind))
    currency.update(fetch_stash(league, "Beast"))
    return {
        "league": league,
        "source": "poe.ninja",
        "fetched_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "currency": currency,
        "bases": fetch_bases(league),
    }


def load_snapshot(path: Path | None, league: str | None, cache_dir: Path) -> dict:
    """Use a given snapshot file, or a cached one under 15 minutes old, or fetch a new one."""
    if path is not None:
        return json.loads(Path(path).read_text())
    cache = cache_dir / f"prices-{league or 'current'}.json"
    if cache.exists() and time.time() - cache.stat().st_mtime < MAX_AGE_S:
        return json.loads(cache.read_text())
    snap = fetch_snapshot(league)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(snap))
    return snap


def base_options(snapshot: dict, base: str, min_ilvl: int, influences: tuple[str, ...]) -> list[tuple[int, float]]:
    """(item level, price) for every listed base at or above min_ilvl with exactly these influences."""
    want = "/".join(sorted(i.lower() for i in influences))
    out = []
    for key, price in snapshot.get("bases", {}).items():
        name, ilvl, infl = key.split("|")
        if name != base:
            continue
        have = "/".join(sorted(x for x in infl.lower().split("/") if x))
        if have == want and int(ilvl) >= min_ilvl:
            out.append((int(ilvl), price))
    return sorted(out)
