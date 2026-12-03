"""The crafting model: compressed item states and what each crafting action does to them.

An item state keeps only what matters for the goal:

* rarity: N (normal), M (magic) or R (rare),
* for each requirement, a status: absent, good (right tier), bad (same mod
  group at a lower tier, which blocks the group), crafted (from the bench),
  or fractured (permanent),
* how many prefix and suffix slots hold junk, meaning any other mod.

Roll odds come from spawn weights. A new mod is picked with probability
weight / total weight of every mod that could still roll: its affix side has a
free slot and its group is not already on the item. Junk mods are tracked by
count, so the weight they remove from the pool is approximated by the average
junk group's weight on that side.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .gamedata import Base, GameData, Mod
from .requirements import MatchResult, Requirement, _better_or_equal

ABSENT, GOOD, BAD, CRAFTED, FRACTURED = 0, 1, 2, 3, 4
STATUS_NAMES = {ABSENT: "missing", GOOD: "hit", BAD: "low tier", CRAFTED: "bench", FRACTURED: "fractured"}

# How many mods a reforge (Chaos, Alchemy, Essence) gives a rare, and how many
# a Transmutation or Alteration gives a magic item. These follow the PoE wiki;
# the jewel and magic splits are best guesses until checked (see README).
RARE_MOD_COUNT = {4: 8 / 12, 5: 3 / 12, 6: 1 / 12}
RARE_JEWEL_MOD_COUNT = {3: 0.5, 4: 0.5}
MAGIC_MOD_COUNT = {1: 0.5, 2: 0.5}

State = tuple  # (rarity, statuses, junk_prefixes, junk_suffixes)
Dist = dict  # State -> probability


@dataclass
class Action:
    name: str  # what the player does, e.g. "Chaos Orb"
    cost: float  # chaos equivalent
    outcomes: Dist
    currency: dict[str, float] = field(default_factory=dict)  # currency name -> count used


@dataclass
class ReqInfo:
    req: Requirement
    side: str  # Prefix | Suffix
    good_w: float
    bad_w: float
    bench: list[Mod]


class CraftModel:
    def __init__(self, data: GameData, match: MatchResult, prices: "PriceBook", fractured: int | None = None):
        self.data = data
        self.base: Base = match.base
        self.match = match
        self.prices = prices
        self.max_affix = match.base.max_affixes
        self.is_jewel = match.base.item_class == "Jewel"
        self.rare_count = RARE_JEWEL_MOD_COUNT if self.is_jewel else RARE_MOD_COUNT
        self.fractured = fractured  # index of a requirement fractured on the starting base

        pool = match.pool
        self.reqs: list[ReqInfo] = []
        req_groups = {r.group for r in match.requirements}
        bench_mods = data.bench_for(match.base)
        for r in match.requirements:
            good = sum(w for m, w in pool if m.id in r.acceptable)
            bad = sum(w for m, w in pool if m.group == r.group and m.id not in r.acceptable)
            bench = [m for m in bench_mods if m.group == r.group and (r.bench_only and m.id in r.acceptable or
                                                                        (not r.bench_only and _better_or_equal(m, r.matched)))]
            self.reqs.append(ReqInfo(r, r.affix, float(good), float(bad), bench))
        self.junk_w: dict[str, float] = {}
        self.junk_avg: dict[str, float] = {}
        for side in ("Prefix", "Suffix"):
            groups: dict[str, float] = defaultdict(float)
            for m, w in pool:
                if m.affix == side and m.group not in req_groups:
                    groups[m.group] += w
            self.junk_w[side] = sum(groups.values())
            self.junk_avg[side] = self.junk_w[side] / len(groups) if groups else 0.0
        self._cache: dict = {}

    # ----- state helpers -------------------------------------------------
    def start_state(self) -> State:
        st = [ABSENT] * len(self.reqs)
        if self.fractured is not None:
            st[self.fractured] = FRACTURED
        return ("N", tuple(st), 0, 0)

    def is_goal(self, s: State) -> bool:
        key = ("goal", s[1])
        hit = self._cache.get(key)
        if hit is None:
            hit = self._cache[key] = self._is_goal(s)
        return hit

    def _is_goal(self, s: State) -> bool:
        _, st, _, _ = s
        for info, x in zip(self.reqs, st):
            if info.req.bench_only:
                if x != CRAFTED:
                    return False
            elif x not in (GOOD, CRAFTED, FRACTURED):
                return False
        return True

    def counts(self, s: State) -> tuple[int, int]:
        _, st, jp, js = s
        p, q = jp, js
        for info, x in zip(self.reqs, st):
            if x != ABSENT:
                if info.side == "Prefix":
                    p += 1
                else:
                    q += 1
        return p, q

    def limit(self, rarity: str) -> int:
        return 1 if rarity == "M" else self.max_affix

    def n_mods(self, s: State) -> int:
        p, q = self.counts(s)
        return p + q

    def describe(self, s: State) -> str:
        rarity, st, jp, js = s
        parts = [{"N": "Normal", "M": "Magic", "R": "Rare"}[rarity]]
        for info, x in zip(self.reqs, st):
            if x != ABSENT:
                parts.append(f"{_short(info.req.label)}: {STATUS_NAMES[x]}")
        if jp:
            parts.append(f"{jp} other prefix" + ("es" if jp > 1 else ""))
        if js:
            parts.append(f"{js} other suffix" + ("es" if js > 1 else ""))
        return ", ".join(parts)

    # ----- primitive transitions -----------------------------------------
    def add_random(self, s: State) -> Dist:
        """Add one random mod (Exalt, Augment, Regal, and each step of a reforge)."""
        rarity, st, jp, js = s
        lim = self.limit(rarity)
        p, q = self.counts(s)
        open_side = {"Prefix": p < lim, "Suffix": q < lim}
        opts: list[tuple[float, State]] = []
        for i, (info, x) in enumerate(zip(self.reqs, st)):
            if x == ABSENT and open_side[info.side]:
                if info.good_w > 0:
                    opts.append((info.good_w, (rarity, _set(st, i, GOOD), jp, js)))
                if info.bad_w > 0:
                    opts.append((info.bad_w, (rarity, _set(st, i, BAD), jp, js)))
        if open_side["Prefix"]:
            w = max(0.0, self.junk_w["Prefix"] - jp * self.junk_avg["Prefix"])
            if w > 0:
                opts.append((w, (rarity, st, jp + 1, js)))
        if open_side["Suffix"]:
            w = max(0.0, self.junk_w["Suffix"] - js * self.junk_avg["Suffix"])
            if w > 0:
                opts.append((w, (rarity, st, jp, js + 1)))
        total = sum(w for w, _ in opts)
        if total <= 0:
            return {}
        out: Dist = defaultdict(float)
        for w, ns in opts:
            out[ns] += w / total
        return dict(out)

    def fill_to(self, start: Dist, count_dist: dict[int, float]) -> Dist:
        """From each start state, add random mods until the item has n mods, n drawn from count_dist."""
        out: Dist = defaultdict(float)
        for s0, p0 in start.items():
            layer: Dist = {s0: 1.0}
            have = self.n_mods(s0)
            max_n = max(count_dist)
            for n in range(have, max_n + 1):
                pn = count_dist.get(n, 0.0)
                if pn > 0:
                    for s, p in layer.items():
                        out[s] += p0 * pn * p
                if n == max_n:
                    break
                nxt: Dist = defaultdict(float)
                for s, p in layer.items():
                    adds = self.add_random(s)
                    if not adds:  # item is full; stays as it is
                        nxt[s] += p
                    for ns, q in adds.items():
                        nxt[ns] += p * q
                layer = nxt
            if have > max_n:
                out[s0] += p0
        return dict(out)

    def cleared(self, s: State, rarity: str) -> State:
        """Remove every non-fractured mod."""
        _, st, _, _ = s
        return (rarity, tuple(FRACTURED if x == FRACTURED else ABSENT for x in st), 0, 0)

    def remove_random(self, s: State) -> Dist:
        rarity, st, jp, js = s
        opts: list[State] = []
        for i, x in enumerate(st):
            if x in (GOOD, BAD, CRAFTED):
                opts.append((rarity, _set(st, i, ABSENT), jp, js))
        opts += [(rarity, st, jp - 1, js)] * jp
        opts += [(rarity, st, jp, js - 1)] * js
        if not opts:
            return {}
        out: Dist = defaultdict(float)
        for ns in opts:
            out[ns] += 1 / len(opts)
        return dict(out)

    # ----- actions ---------------------------------------------------------
    def actions(self, s: State) -> list[Action]:
        key = ("actions", s)
        if key in self._cache:
            return self._cache[key]
        rarity, st, jp, js = s
        pb = self.prices
        acts: list[Action] = []
        has_crafted = CRAFTED in st

        def act(name: str, outcomes: Dist, currency: dict[str, float]) -> None:
            if not outcomes:
                return
            cost = pb.cost(currency)
            if cost is None:
                return
            acts.append(Action(name, cost, outcomes, currency))

        if rarity == "N":
            act("Orb of Alchemy", self.fill_to({self.cleared(s, "R"): 1.0}, self.rare_count), {"Orb of Alchemy": 1})
            if not self.is_jewel:
                for ess, mod in self._essences():
                    act(ess, self._essence_outcome(s, mod), {ess: 1})
            act("Orb of Transmutation", self.fill_to({self.cleared(s, "M"): 1.0}, _shift(MAGIC_MOD_COUNT, self.n_mods(s))),
                {"Orb of Transmutation": 1})
        elif rarity == "M":
            act("Orb of Alteration", self.fill_to({self.cleared(s, "M"): 1.0}, _shift(MAGIC_MOD_COUNT, self.n_mods(self.cleared(s, "M")))),
                {"Orb of Alteration": 1})
            p, q = self.counts(s)
            if p < 1 or q < 1:
                act("Orb of Augmentation", self.add_random(s), {"Orb of Augmentation": 1})
            act("Regal Orb", self.add_random(("R",) + s[1:]), {"Regal Orb": 1})
            act("Orb of Annulment", self.remove_random(s), {"Orb of Annulment": 1})
            act("Orb of Scouring", {self.cleared(s, "N"): 1.0}, {"Orb of Scouring": 1})
        else:  # rare
            act("Chaos Orb", self._reroll_rare(s), {"Chaos Orb": 1})
            if not self.is_jewel:
                for ess, mod in self._essences():
                    act(ess, self._essence_outcome(s, mod), {ess: 1})
            act("Exalted Orb", self.add_random(s), {"Exalted Orb": 1})
            act("Orb of Annulment", self.remove_random(s), {"Orb of Annulment": 1})
            act("Orb of Scouring", {self.cleared(s, "N"): 1.0}, {"Orb of Scouring": 1})
            if not has_crafted and not self.is_jewel:
                lock_cost = _lock_cost(self.base.item_class)
                p, q = self.counts(s)
                # The metamod is itself a crafted mod on the other side, so that side needs a free slot.
                if q < self.limit("R") and any(x in (GOOD, BAD) for i, x in enumerate(st) if self.reqs[i].side == "Prefix"):
                    act("Lock prefixes on the bench, then Orb of Scouring",
                        {self._scour_side(s, "Suffix"): 1.0}, {**lock_cost, "Orb of Scouring": 1})
                if p < self.limit("R") and any(x in (GOOD, BAD) for i, x in enumerate(st) if self.reqs[i].side == "Suffix"):
                    act("Lock suffixes on the bench, then Orb of Scouring",
                        {self._scour_side(s, "Prefix"): 1.0}, {**lock_cost, "Orb of Scouring": 1})

        # Bench crafts: one crafted mod at a time, into a free slot of its side.
        if rarity in ("M", "R") and not has_crafted:
            p, q = self.counts(s)
            lim = self.limit(rarity)
            for i, info in enumerate(self.reqs):
                if st[i] != ABSENT or not info.bench:
                    continue
                if (info.side == "Prefix" and p >= lim) or (info.side == "Suffix" and q >= lim):
                    continue
                craft = f"Bench: {_short(info.req.label, 48)}"
                cost = BENCH_COSTS.get(info.bench[0].lines[0], {craft: 1})
                act(craft, {(rarity, _set(st, i, CRAFTED), jp, js): 1.0}, cost)
        self._cache[key] = acts
        return acts

    def _scour_side(self, s: State, side: str) -> State:
        """Remove every non-fractured mod on one side (the other side is locked by a metamod)."""
        _, st, jp, js = s
        st = tuple(ABSENT if (self.reqs[i].side == side and x != FRACTURED) else x for i, x in enumerate(st))
        if side == "Prefix":
            jp = 0
        else:
            js = 0
        ns = ("R", st, jp, js)
        return ns if self.n_mods(ns) > 0 else ("N", st, jp, js)

    def _essences(self) -> list[tuple[str, Mod]]:
        key = "essences"
        if key not in self._cache:
            useful = []
            req_groups = {info.req.group for info in self.reqs}
            for ess, mod in self.data.essences_for(self.base):
                if mod.group in req_groups and self.prices.has(ess.name):
                    useful.append((ess.name, mod))
            self._cache[key] = useful
        return self._cache[key]

    def _essence_outcome(self, s: State, mod: Mod) -> Dist:
        key = ("essence", self.cleared(s, "R"), mod.id)
        if key not in self._cache:
            self._cache[key] = self._essence_outcome_uncached(s, mod)
        return self._cache[key]

    def _essence_outcome_uncached(self, s: State, mod: Mod) -> Dist:
        base = self.cleared(s, "R")
        _, st, jp, js = base
        for i, info in enumerate(self.reqs):
            if info.req.group == mod.group:
                if st[i] == FRACTURED:
                    return {}
                st = _set(st, i, GOOD if mod.id in info.req.acceptable or _better_or_equal(mod, info.req.matched) else BAD)
                break
        else:
            if mod.affix == "Prefix":
                jp += 1
            else:
                js += 1
        return self.fill_to({("R", st, jp, js): 1.0}, self.rare_count)

    def _reroll_rare(self, s: State) -> Dist:
        key = ("reroll", self.cleared(s, "R"))
        if key not in self._cache:
            self._cache[key] = self.fill_to({self.cleared(s, "R"): 1.0}, self.rare_count)
        return self._cache[key]


# Known bench costs (PoE wiki, Crafting Bench page). Crafts not listed fall back to
# PriceBook.bench_default and are reported as assumed.
BENCH_COSTS: dict[str, dict[str, float]] = {
    "Trigger a Socketed Spell when you Use a Skill, with a 8 second Cooldown": {"Chaos Orb": 3},
    "+(15-25) to maximum Life": {"Orb of Alteration": 1},
}

WEAPON_CLASSES = {
    "Wand", "Sceptre", "Dagger", "Rune Dagger", "Claw", "One Handed Axe", "One Handed Mace", "One Handed Sword",
    "Thrusting One Handed Sword", "Two Handed Axe", "Two Handed Mace", "Two Handed Sword", "Bow", "Staff", "Warstaff",
}
JEWELLERY_CLASSES = {"Ring", "Amulet", "Belt"}


def _lock_cost(item_class: str) -> dict[str, float]:
    """Bench cost of "Prefix/Suffix Modifiers cannot be changed" (PoE wiki, Crafting Bench page, 3.30 costs)."""
    if item_class in WEAPON_CLASSES:
        return {"Divine Orb": 4, "Sacred Orb": 1}
    if item_class in JEWELLERY_CLASSES:
        return {"Divine Orb": 4, "Exalted Orb": 8}
    return {"Divine Orb": 4, "Blessed Orb": 4}


def _set(t: tuple, i: int, v: int) -> tuple:
    lst = list(t)
    lst[i] = v
    return tuple(lst)


def _shift(dist: dict[int, float], have: int) -> dict[int, float]:
    """Magic mod counts on top of mods already present (a fractured mod counts)."""
    if have == 0:
        return dist
    return {max(n, have): p for n, p in dist.items()}


def _short(text: str, n: int = 40) -> str:
    text = text.split(" / ")[0]
    return text if len(text) <= n else text[: n - 1] + "…"


class PriceBook:
    """Prices in chaos orbs for currencies and bench crafts."""

    def __init__(self, prices: dict[str, float], bench_default: float | None = None):
        self.prices = dict(prices)
        self.bench_default = bench_default
        self.missing: set[str] = set()

    def has(self, name: str) -> bool:
        return name in self.prices

    def price(self, name: str) -> float | None:
        if name in self.prices:
            return self.prices[name]
        if name.startswith("Bench:") and self.bench_default is not None:
            self.missing.add(name)
            return self.bench_default
        self.missing.add(name)
        return None

    def cost(self, currency: dict[str, float]) -> float | None:
        total = 0.0
        for name, n in currency.items():
            p = self.price(name)
            if p is None:
                return None
            total += p * n
        return total
