"""Unique item and skill gem prices from poe.ninja, cached on disk."""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from ..gamedata import default_cache_dir

NINJA = "https://poe.ninja/poe1/api/economy/stash/current"
UNIQUE_TYPES = ["UniqueWeapon", "UniqueArmour", "UniqueAccessory", "UniqueJewel", "UniqueFlask"]
USER_AGENT = "poecraft/0.1 (personal build advisor)"
MAX_AGE_S = 3600


@dataclass
class Prices:
    league: str
    fetched_utc: str
    divine_chaos: float
    regret_chaos: float
    uniques: dict[str, float]  # name -> chaos
    gems: dict[str, float]     # PoB gem name (without " Support") -> chaos

    @classmethod
    def empty(cls, league: str) -> "Prices":
        return cls(league=league, fetched_utc="", divine_chaos=100.0, regret_chaos=1.0, uniques={}, gems={})

    def unique(self, name: str) -> float | None:
        return self.uniques.get(name)

    def gem(self, name: str) -> float | None:
        return self.gems.get(name) or self.gems.get(f"{name} Support")


def from_snapshot(d: dict) -> Prices:
    """Build Prices from the compact snapshot format (see tests/fixtures/ninja_*.json)."""
    gems = {}
    for name, v in d.get("gems", {}).items():
        price = v[0] if isinstance(v, list) else v
        gems[name] = price
        if name.endswith(" Support"):
            gems.setdefault(name[: -len(" Support")], price)
    return Prices(
        league=d.get("league", ""),
        fetched_utc=d.get("fetched_utc", ""),
        divine_chaos=d.get("divine_chaos") or 100.0,
        regret_chaos=d.get("regret_chaos") or 1.0,
        uniques={k: (v[0] if isinstance(v, list) else v) for k, v in d.get("uniques", {}).items()},
        gems=gems,
    )


def _get(path: str, **params: str) -> dict:
    url = f"{NINJA}/{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def fetch_snapshot(league: str) -> dict:
    """Download prices from poe.ninja into the compact snapshot format."""
    uniques: dict[str, list] = {}
    for t in UNIQUE_TYPES:
        for line in _get("item/overview", league=league, type=t).get("lines", []):
            if line.get("links") or line.get("mutatedModifiers") or (line.get("listingCount") or 0) < 2:
                continue
            prev = uniques.get(line["name"])
            if prev is None or line["chaosValue"] < prev[0]:
                uniques[line["name"]] = [round(line["chaosValue"], 1), line.get("listingCount")]
    gems: dict[str, list] = {}
    for line in _get("item/overview", league=league, type="SkillGem").get("lines", []):
        if line.get("corrupted") or (line.get("listingCount") or 0) < 3:
            continue
        prev = gems.get(line["name"])
        if prev is None or line["chaosValue"] < prev[0]:
            gems[line["name"]] = [round(line["chaosValue"], 1), line.get("gemLevel"), line.get("gemQuality") or 0]
    divine = regret = None
    for line in _get("currency/overview", league=league, type="Currency").get("lines", []):
        if line.get("currencyTypeName") == "Divine Orb":
            divine = line.get("chaosEquivalent")
        elif line.get("currencyTypeName") == "Orb of Regret":
            regret = line.get("chaosEquivalent")
    return {
        "league": league,
        "fetched_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "poe.ninja stash item overview",
        "divine_chaos": divine,
        "regret_chaos": regret,
        "uniques": uniques,
        "gems": gems,
    }


def load_prices(league: str, *, cache_dir: Path | None = None, snapshot: Path | None = None,
                max_age_s: int = MAX_AGE_S) -> Prices:
    """Prices for a league: a given snapshot file, else a fresh cache, else poe.ninja (falling back to a stale cache)."""
    if snapshot:
        return from_snapshot(json.loads(Path(snapshot).read_text(encoding="utf-8")))
    path = (cache_dir or default_cache_dir()) / "ninja" / f"{league.lower()}.json"
    if path.exists() and time.time() - path.stat().st_mtime < max_age_s:
        return from_snapshot(json.loads(path.read_text(encoding="utf-8")))
    try:
        d = fetch_snapshot(league)
    except Exception:
        if path.exists():
            return from_snapshot(json.loads(path.read_text(encoding="utf-8")))
        raise
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(d), encoding="utf-8")
    return from_snapshot(d)
