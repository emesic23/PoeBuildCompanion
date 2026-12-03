"""Turn a parsed item into crafting requirements.

Each explicit line is matched to the mod (and tier) that produces it. A
requirement is then "a mod from this group at this tier or better". Tiers are
compared on their roll ranges: a mod is acceptable when every one of its range
minimums is at least the matched tier's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from .gamedata import Base, GameData, Mod
from .itemtext import ParsedItem

_RANGE = re.compile(r"\((-?[\d.]+)-(-?[\d.]+)\)")
_NUM = re.compile(r"\d+(?:\.\d+)?")


def skeleton(text: str) -> str:
    """Text with every number or roll range replaced by '#', and '+' signs dropped."""
    s = _RANGE.sub("#", text)
    s = _NUM.sub("#", s)
    s = s.replace("+#", "#").replace("-#", "#")
    return re.sub(r"\s+", " ", s).strip().lower()


def ranges(template: str) -> list[tuple[float, float]]:
    """Roll ranges of a template line, including fixed numbers as (n, n)."""
    out: list[tuple[float, float]] = []
    pos = 0
    for m in re.finditer(r"\((-?[\d.]+)-(-?[\d.]+)\)|(\d+(?:\.\d+)?)", template):
        if m.group(3) is not None:
            v = float(m.group(3))
            out.append((v, v))
        else:
            a, b = float(m.group(1)), float(m.group(2))
            out.append((min(a, b), max(a, b)))
        pos = m.end()
    return out


def merged_variant(mod: Mod) -> Mod | None:
    """The game shows some two-stat mods as one line, e.g. "Attack Speed" + "Cast Speed"
    becomes "Attack and Cast Speed". Return a one-line variant for matching."""
    if len(mod.lines) != 2:
        return None
    a, b = mod.lines
    if "Attack Speed" in a and a.replace("Attack Speed", "Cast Speed") == b:
        return replace(mod, lines=(a.replace("Attack Speed", "Attack and Cast Speed"),))
    return None


def values(line: str) -> list[float]:
    return [float(x) for x in _NUM.findall(line)]


@dataclass
class Requirement:
    label: str  # the item line as written
    affix: str  # Prefix | Suffix
    group: str
    acceptable: frozenset[str]  # mod ids that satisfy it
    matched: Mod
    bench_only: bool = False

    @property
    def tier_text(self) -> str:
        return self.matched.text


@dataclass
class MatchResult:
    base: Base
    item_level: int
    influences: tuple[str, ...]
    requirements: list[Requirement] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    pool: list[tuple[Mod, float]] = field(default_factory=list)
    extra_tags: tuple[str, ...] = ()  # item tags beyond the base's (a cluster jewel's skill)


def _fits(mod: Mod, item_lines: list[str]) -> float:
    """Distance of the item's values from the mod's ranges; 0 means inside every range."""
    dist = 0.0
    for tmpl, line in zip(mod.lines, item_lines):
        rs, vs = ranges(tmpl), values(line)
        if len(rs) != len(vs):
            return float("inf")
        for (lo, hi), v in zip(rs, vs):
            if v < lo:
                dist += lo - v
            elif v > hi:
                dist += v - hi
    return dist


def _better_or_equal(mod: Mod, ref: Mod) -> bool:
    rm = [r for ln in ref.lines for r in ranges(ln)]
    mm = [r for ln in mod.lines for r in ranges(ln)]
    if len(rm) != len(mm):
        return False
    return all(a[0] >= b[0] for a, b in zip(mm, rm))


def _tier_floor(mod: Mod, same_group: list[Mod], slack: int) -> Mod:
    """The mod `slack` tiers below `mod` in its group (tiers ordered by their roll ranges)."""
    if slack <= 0:
        return mod
    tiers = sorted(
        (m for m in same_group if len(m.lines) == len(mod.lines)),
        key=lambda m: [r[0] for ln in m.lines for r in ranges(ln)],
    )
    ids = [m.id for m in tiers]
    if mod.id not in ids:
        return mod
    return tiers[max(0, ids.index(mod.id) - slack)]


def match_item(item: ParsedItem, data: GameData, ilvl: int | None = None, slack: int = 0) -> MatchResult:
    """Match item lines to mods. `slack` lets every line accept that many tiers below the one written."""
    base = data.bases.get(item.base_name) or data.find_base(item.base_name)
    if base is None:
        raise ValueError(f"unknown base type: {item.base_name!r}")
    ilvl = ilvl or item.item_level or 86
    influences = tuple(i for i in item.influences if i in ("shaper", "elder", "crusader", "redeemer", "hunter", "warlord"))
    extra: tuple[str, ...] = ()
    if base.mod_source == "cluster":
        extra = data.cluster_tags(item.cluster_skill, [ln.text for ln in item.lines if ln.kind == "enchant"])
    pool = data.mod_pool(base, ilvl, influences, extra)
    # Tiers above the item level still identify the line, so index the pool at max level.
    full_pool = data.mod_pool(base, 100, influences, extra)
    bench = data.bench_for(base)

    index: dict[str, list[Mod]] = {}
    for mod, _ in full_pool:
        index.setdefault(skeleton(mod.lines[0]), []).append(mod)
        variant = merged_variant(mod)
        if variant is not None:
            index.setdefault(skeleton(variant.lines[0]), []).append(variant)
    bench_index: dict[str, list[Mod]] = {}
    for mod in bench:
        bench_index.setdefault(skeleton(mod.lines[0]), []).append(mod)

    result = MatchResult(base, ilvl, influences, pool=pool, extra_tags=extra)
    texts = [ln.text for ln in item.explicits]
    kinds = [ln.kind for ln in item.explicits]
    used = [False] * len(texts)
    skels = [skeleton(t) for t in texts]

    for i, text in enumerate(texts):
        if used[i]:
            continue
        from_bench = kinds[i] == "crafted"
        cands = (bench_index if from_bench else index).get(skels[i], [])
        if not cands and not from_bench and skels[i] in bench_index:
            # No mod rolls this line (PoB often drops the {crafted} marker): it must come from the bench.
            from_bench = True
            cands = bench_index[skels[i]]
        best: tuple[float, int, Mod, list[int]] | None = None
        for mod in cands:
            # Find the item lines for every line of a (possibly multi-line) mod.
            idxs = [i]
            ok = True
            for extra in mod.lines[1:]:
                sk = skeleton(extra)
                j = next((j for j in range(len(texts)) if not used[j] and j not in idxs and skels[j] == sk), None)
                if j is None:
                    ok = False
                    break
                idxs.append(j)
            if not ok:
                continue
            d = _fits(mod, [texts[j] for j in idxs])
            # Prefer exact fits, then mods covering more lines, then lower tiers.
            key = (d, -len(idxs), mod.level)
            if best is None or key < (best[0], -len(best[3]), best[2].level):
                best = (d, len(idxs), mod, idxs)
        if best is None:
            result.unmatched.append(text)
            continue
        _, _, mod, idxs = best
        mod = data.mods.get(mod.id, mod)  # undo a merged one-line variant
        for j in idxs:
            used[j] = True
        if from_bench:
            acceptable = frozenset({mod.id})
        else:
            group = [m for m, _ in full_pool if m.group == mod.group and m.affix == mod.affix]
            floor = _tier_floor(mod, group, slack)
            acceptable = frozenset(m.id for m in group if _better_or_equal(m, floor))
        label = " / ".join(texts[j] for j in idxs)
        result.requirements.append(Requirement(label, mod.affix, mod.group, acceptable, mod, bench_only=from_bench))
    return result
