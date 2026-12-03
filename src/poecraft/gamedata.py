"""Game data for PoE 1, read from Path of Building's generated data files.

PoB's ``src/Data`` folder carries, for every explicit mod: its text, affix type,
required item level, mod group, spawn weights per item tag, and tags. That is
everything the planner needs to compute roll odds. Files are downloaded once
from GitHub and cached on disk.
"""

from __future__ import annotations

import os
import re
import urllib.request
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from .lua_table import LuaTable, parse_assignments, parse_return_table

POB_REPO_RAW = "https://raw.githubusercontent.com/PathOfBuildingCommunity/PathOfBuilding"
DEFAULT_POB_REF = os.environ.get("POECRAFT_POB_REF", "dev")

# Files we read, relative to src/Data.
MOD_FILES = {"explicit": "ModExplicit", "jewel": "ModJewel", "abyss": "ModJewelAbyss", "cluster": "ModJewelCluster"}
BASE_FILES = [
    "amulet", "axe", "belt", "body", "boots", "bow", "claw", "dagger", "fishing", "flask",
    "gloves", "helmet", "jewel", "mace", "quiver", "ring", "shield", "staff", "sword", "wand",
]
OTHER_FILES = ["Essence", "ModMaster"]

INFLUENCES = ("shaper", "elder", "crusader", "redeemer", "hunter", "warlord")
# PoB's influenceTags keys -> the influence names shown on items.
_INFLUENCE_KEY = {
    "shaper": "shaper", "elder": "elder", "adjudicator": "warlord", "basilisk": "hunter",
    "crusader": "crusader", "eyrie": "redeemer",
}


def default_cache_dir() -> Path:
    return Path(os.environ.get("POECRAFT_CACHE", Path.home() / ".cache" / "poecraft"))


def fetch_pob_file(rel: str, cache_dir: Path, ref: str = DEFAULT_POB_REF) -> str:
    path = cache_dir / "pob" / ref / f"{rel}.lua"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        url = f"{POB_REPO_RAW}/{ref}/src/Data/{rel}.lua"
        req = urllib.request.Request(url, headers={"User-Agent": "poecraft/0.1"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            path.write_bytes(resp.read())
    return path.read_text(encoding="utf-8")


@dataclass(frozen=True)
class Mod:
    id: str
    affix: str  # "Prefix" or "Suffix" (or other types we ignore)
    name: str
    lines: tuple[str, ...]
    level: int
    group: str
    weight_keys: tuple[str, ...]
    weight_vals: tuple[int, ...]
    tags: tuple[str, ...]
    source: str = "explicit"  # explicit | jewel | abyss | bench | essence
    trade_hashes: tuple[int, ...] = ()  # trade site stat ids are "explicit.stat_<hash>"
    gen_keys: tuple[str, ...] = ()  # generation weights: percent multipliers on the spawn weight
    gen_vals: tuple[int, ...] = ()

    def weight_for(self, item_tags: frozenset[str]) -> float:
        """Spawn weight on an item: the first weight key present in the item's tags wins, times the
        first generation weight whose tag the item has (RePoE: e.g. attack mods at 50% on wands)."""
        w = 0
        for k, v in zip(self.weight_keys, self.weight_vals):
            if k in item_tags:
                w = v
                break
        if w:
            for k, v in zip(self.gen_keys, self.gen_vals):
                if k in item_tags:
                    return w * v / 100
        return w

    @property
    def text(self) -> str:
        return " / ".join(self.lines)


@dataclass(frozen=True)
class Base:
    name: str
    item_class: str  # PoB "type", e.g. "Wand", "Shield", "Jewel"
    sub_type: str | None
    tags: frozenset[str]
    influence_tags: dict[str, str]
    implicit: str | None

    @property
    def max_affixes(self) -> int:
        """Max prefixes (and suffixes) on a rare."""
        return 2 if self.item_class == "Jewel" else 3

    def tags_with(self, influences: tuple[str, ...] = ()) -> frozenset[str]:
        extra = set()
        for key, tag in self.influence_tags.items():
            if _INFLUENCE_KEY.get(key, key) in influences:
                extra.add(tag)
        return self.tags | extra

    @property
    def mod_source(self) -> str:
        if self.item_class == "Jewel":
            return {"Abyss": "abyss", "Cluster": "cluster"}.get(self.sub_type or "", "jewel")
        return "explicit"


@dataclass
class BenchCraft:
    mod: Mod
    item_classes: frozenset[str]


@dataclass
class Essence:
    name: str
    tier: int
    mods: dict[str, str]  # item class -> mod id


@dataclass
class GameData:
    mods: dict[str, Mod]
    mods_by_source: dict[str, list[Mod]]
    bases: dict[str, Base]
    essences: list[Essence]
    bench: list[BenchCraft] = field(default_factory=list)
    cluster_skill_tags: dict[str, str] = field(default_factory=dict)  # "Cluster Jewel Skill" key -> mod tag
    cluster_enchants: dict[str, str] = field(default_factory=dict)  # enchant line (lowercase) -> skill key

    def cluster_tags(self, skill: str | None, enchants: list[str] = ()) -> tuple[str, ...]:
        """A cluster jewel's skill tag, from PoB's skill key or from its "grant:" enchantment line."""
        if not skill:
            skill = next((self.cluster_enchants[e.lower()] for e in enchants if e.lower() in self.cluster_enchants), None)
        if not skill:
            return ()
        return (self.cluster_skill_tags.get(skill, skill),)

    @cached_property
    def base_names_by_length(self) -> list[str]:
        return sorted(self.bases, key=len, reverse=True)

    def find_base(self, text: str) -> Base | None:
        if text in self.bases:
            return self.bases[text]
        for name in self.base_names_by_length:
            if re.search(rf"\b{re.escape(name)}\b", text):
                return self.bases[name]
        return None

    def mod_pool(self, base: Base, ilvl: int, influences: tuple[str, ...] = (),
                 extra_tags: tuple[str, ...] = ()) -> list[tuple[Mod, float]]:
        """Every prefix/suffix that can roll on this base at this item level, with weights.
        extra_tags: tags the item has beyond its base's, e.g. a cluster jewel's skill tag."""
        tags = base.tags_with(influences) | frozenset(extra_tags)
        pool = []
        for mod in self.mods_by_source[base.mod_source]:
            if mod.affix not in ("Prefix", "Suffix") or mod.level > ilvl:
                continue
            w = mod.weight_for(tags)
            if w > 0:
                pool.append((mod, w))
        return pool

    def essences_for(self, base: Base) -> list[tuple[Essence, Mod]]:
        out = []
        for ess in self.essences:
            mid = ess.mods.get(base.item_class)
            if mid and mid in self.mods:
                out.append((ess, self.mods[mid]))
        return out

    def bench_for(self, base: Base) -> list[Mod]:
        return [b.mod for b in self.bench if base.item_class in b.item_classes]


def _mod_from_lua(mid: str, t: LuaTable, source: str) -> Mod:
    return Mod(
        id=mid,
        affix=t.get("type", ""),
        name=t.get("affix", ""),
        lines=tuple(x for x in t.items if isinstance(x, str)),
        level=int(t.get("level", 1)),
        group=t.get("group", mid),
        weight_keys=tuple(t["weightKey"].items) if "weightKey" in t else (),
        weight_vals=tuple(int(v) for v in t["weightVal"].items) if "weightVal" in t else (),
        tags=tuple(t["modTags"].items) if "modTags" in t else (),
        source=source,
        trade_hashes=tuple(int(k) for k in t["tradeHashes"].keyed) if "tradeHashes" in t else (),
        gen_keys=tuple(t["weightMultiplierKey"].items) if "weightMultiplierKey" in t else (),
        gen_vals=tuple(int(v) for v in t["weightMultiplierVal"].items) if "weightMultiplierVal" in t else (),
    )


def load_gamedata(cache_dir: Path | None = None, ref: str = DEFAULT_POB_REF) -> GameData:
    cache_dir = cache_dir or default_cache_dir()
    mods: dict[str, Mod] = {}
    by_source: dict[str, list[Mod]] = {}
    for source, rel in MOD_FILES.items():
        table = parse_return_table(fetch_pob_file(rel, cache_dir, ref))
        lst = []
        for mid, t in table.keyed.items():
            m = _mod_from_lua(mid, t, source)
            mods[mid] = m
            lst.append(m)
        by_source[source] = lst

    bases: dict[str, Base] = {}
    for rel in BASE_FILES:
        try:
            text = fetch_pob_file(f"Bases/{rel}", cache_dir, ref)
        except Exception:  # a base file may be renamed upstream; skip it
            continue
        for name, t in parse_assignments(text, "itemBases").items():
            tags = frozenset(k for k, v in t.get("tags", LuaTable()).keyed.items() if v)
            infl = {k: v for k, v in t.get("influenceTags", LuaTable()).keyed.items()}
            bases[name] = Base(name, t.get("type", ""), t.get("subType"), tags, infl, t.get("implicit"))

    essences = []
    for _, t in parse_return_table(fetch_pob_file("Essence", cache_dir, ref)).keyed.items():
        essences.append(Essence(t["name"], int(t.get("tier", 0)), dict(t["mods"].keyed)))

    bench = []
    for i, t in enumerate(parse_return_table(fetch_pob_file("ModMaster", cache_dir, ref)).items):
        m = _mod_from_lua(f"Bench{i}", t, "bench")
        bench.append(BenchCraft(m, frozenset(k for k, v in t.get("types", LuaTable()).keyed.items() if v)))
        mods[m.id] = m

    skill_tags: dict[str, str] = {}
    enchants: dict[str, str] = {}
    try:
        cj = parse_return_table(fetch_pob_file("ClusterJewels", cache_dir, ref))
        for size in cj["jewels"].keyed.values():
            for key, sk in size["skills"].keyed.items():
                skill_tags[key] = sk.get("tag", key)
                for line in sk.get("enchant", LuaTable()).items:
                    enchants[str(line).lower()] = key
    except Exception:  # cluster data missing upstream: cluster jewels fall back to the skill key as tag
        pass

    return GameData(mods, by_source, bases, essences, bench, skill_tags, enchants)
