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

import itertools
import json
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from dataclasses import dataclass, field

from .gamedata import Base, GameData, Mod
from .requirements import MatchResult, Requirement, _better_or_equal, ranges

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


@dataclass(frozen=True)
class Weights:
    good: tuple[float, ...]  # per requirement: weight of acceptable tiers
    bad: tuple[float, ...]  # per requirement: weight of lower tiers of the same group
    junk_p: float
    junk_s: float
    avg_p: float  # average junk group weight, prefix side
    avg_s: float


@dataclass
class ReqInfo:
    req: Requirement
    side: str  # Prefix | Suffix
    good_w: float
    bad_w: float
    bench: list[Mod]


class CraftModel:
    def __init__(self, data: GameData, match: MatchResult, prices: "PriceBook", fractured: int | None = None,
                 allow_missing: int = 0):
        self.allow_missing = allow_missing  # how many requirement lines the finished item may lack
        self.data = data
        self.base: Base = match.base
        self.match = match
        self.prices = prices
        self.max_affix = match.base.max_affixes
        self.is_jewel = match.base.item_class == "Jewel"
        self.rare_count = RARE_JEWEL_MOD_COUNT if self.is_jewel else RARE_MOD_COUNT
        self.fractured = fractured  # index of a requirement fractured on the starting base

        pool = match.pool
        self.pool = pool
        self.reqs: list[ReqInfo] = []
        bench_mods = data.bench_for(match.base)
        for r in match.requirements:
            bench = [m for m in bench_mods if m.group == r.group and (r.bench_only and m.id in r.acceptable or
                                                                        (not r.bench_only and _better_or_equal(m, r.matched)))]
            self.reqs.append(ReqInfo(r, r.affix, 0.0, 0.0, bench))
        self.w0 = self.weights(lambda m: 1.0)
        for info, g, b in zip(self.reqs, self.w0.good, self.w0.bad):
            info.good_w, info.bad_w = g, b
        self._cache: dict = {}

    def weights(self, mult) -> "Weights":
        """Pool weights grouped the way the state needs them, with mult(mod) applied (e.g. fossils)."""
        req_groups = {info.req.group for info in self.reqs}
        good, bad = [], []
        for info in self.reqs:
            r = info.req
            good.append(sum(w * mult(m) for m, w in self.pool if m.id in r.acceptable))
            bad.append(sum(w * mult(m) for m, w in self.pool if m.group == r.group and m.id not in r.acceptable))
        junk, avg = {}, {}
        for side in ("Prefix", "Suffix"):
            groups: dict[str, float] = defaultdict(float)
            for m, w in self.pool:
                if m.affix == side and m.group not in req_groups:
                    groups[m.group] += w * mult(m)
            groups = {g: w for g, w in groups.items() if w > 0}
            junk[side] = sum(groups.values())
            avg[side] = junk[side] / len(groups) if groups else 0.0
        return Weights(tuple(good), tuple(bad), junk["Prefix"], junk["Suffix"], avg["Prefix"], avg["Suffix"])

    # ----- state helpers -------------------------------------------------
    def start_state(self) -> State:
        st = [ABSENT] * len(self.reqs)
        if self.fractured is not None:
            st[self.fractured] = FRACTURED
        return ("N", tuple(st), 0, 0)

    def is_goal(self, s: State) -> bool:
        if s == DEAD:
            return False
        key = ("goal", s[1])
        hit = self._cache.get(key)
        if hit is None:
            hit = self._cache[key] = self._is_goal(s)
        return hit

    def _is_goal(self, s: State) -> bool:
        _, st, _, _ = s
        missing = 0
        for info, x in zip(self.reqs, st):
            if info.req.bench_only:
                missing += x != CRAFTED
            else:
                missing += x not in (GOOD, CRAFTED, FRACTURED)
        return missing <= self.allow_missing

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
        if s == DEAD:
            return "Ruined (a wrong mod was fractured)"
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
    def add_random(self, s: State, W: "Weights | None" = None) -> Dist:
        """Add one random mod (Exalt, Augment, Regal, and each step of a reforge)."""
        W = W or self.w0
        rarity, st, jp, js = s
        lim = self.limit(rarity)
        p, q = self.counts(s)
        open_side = {"Prefix": p < lim, "Suffix": q < lim}
        opts: list[tuple[float, State]] = []
        for i, (info, x) in enumerate(zip(self.reqs, st)):
            if x == ABSENT and open_side[info.side]:
                if W.good[i] > 0:
                    opts.append((W.good[i], (rarity, _set(st, i, GOOD), jp, js)))
                if W.bad[i] > 0:
                    opts.append((W.bad[i], (rarity, _set(st, i, BAD), jp, js)))
        if open_side["Prefix"]:
            w = max(0.0, W.junk_p - jp * W.avg_p)
            if w > 0:
                opts.append((w, (rarity, st, jp + 1, js)))
        if open_side["Suffix"]:
            w = max(0.0, W.junk_s - js * W.avg_s)
            if w > 0:
                opts.append((w, (rarity, st, jp, js + 1)))
        total = sum(w for w, _ in opts)
        if total <= 0:
            return {}
        out: Dist = defaultdict(float)
        for w, ns in opts:
            out[ns] += w / total
        return dict(out)

    def fill_to(self, start: Dist, count_dist: dict[int, float], W: "Weights | None" = None) -> Dist:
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
                    adds = self.add_random(s, W)
                    if not adds:  # item is full; stays as it is
                        nxt[s] += p
                    for ns, q in adds.items():
                        nxt[ns] += p * q
                layer = nxt
            if have > max_n:
                out[s0] += p0
        return dict(out)

    def reforge(self, start: Dist, W: "Weights | None" = None) -> Dist:
        """Fill rares to 4/5/6 mods (3/4 on jewels). A rare always ends with at least one prefix and one
        suffix (PoE wiki, Modifier: "(1 to 3) prefixes and (1 to 3) suffixes"), so a missing side gets
        its mod first, drawn by weight within that side."""
        W = W or self.w0
        forced: Dist = defaultdict(float)
        for s0, p0 in start.items():
            layer: Dist = {s0: 1.0}
            for side in ("Prefix", "Suffix"):
                nxt: Dist = defaultdict(float)
                for s1, p1 in layer.items():
                    p, q = self.counts(s1)
                    if (p if side == "Prefix" else q) > 0:
                        nxt[s1] += p1
                        continue
                    for s2, p2 in (self.add_random(s1, self._only_side(W, side)) or {s1: 1.0}).items():
                        nxt[s2] += p1 * p2
                layer = nxt
            for s1, p1 in layer.items():
                forced[s1] += p0 * p1
        return self.fill_to(dict(forced), self.rare_count, W)

    def _only_side(self, W: "Weights", side: str) -> "Weights":
        keep = [info.side == side for info in self.reqs]
        return Weights(tuple(g if k else 0.0 for g, k in zip(W.good, keep)),
                       tuple(b if k else 0.0 for b, k in zip(W.bad, keep)),
                       W.junk_p if side == "Prefix" else 0.0, W.junk_s if side == "Suffix" else 0.0, W.avg_p, W.avg_s)

    def cleared(self, s: State, rarity: str) -> State:
        """Remove every non-fractured mod."""
        _, st, _, _ = s
        return (rarity, tuple(FRACTURED if x == FRACTURED else ABSENT for x in st), 0, 0)

    def remove_random(self, s: State, keep_crafted: bool = False) -> Dist:
        rarity, st, jp, js = s
        opts: list[State] = []
        for i, x in enumerate(st):
            if x in (GOOD, BAD) or (x == CRAFTED and not keep_crafted):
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
        if s == DEAD:
            return []
        rarity, st, jp, js = s
        pb = self.prices
        acts: list[Action] = []
        has_crafted = CRAFTED in st
        influenced = bool(self.match.influences)

        def act(name: str, outcomes: Dist, currency: dict[str, float]) -> None:
            if not outcomes:
                return
            total = sum(outcomes.values())
            assert abs(total - 1.0) < 1e-6, f"{name}: outcome probabilities sum to {total}"
            cost = pb.cost(currency)
            if cost is None:
                return
            acts.append(Action(name, cost, outcomes, currency))

        if rarity in ("N", "R"):
            for combo, W in self._fossil_combos():
                fkey = ("fossil", self.cleared(s, "R"), combo)
                if fkey not in self._cache:
                    self._cache[fkey] = self.reforge({self.cleared(s, "R"): 1.0}, W)
                act(" + ".join(combo), self._cache[fkey], {**{f: 1 for f in combo}, RESONATORS[len(combo)]: 1})
        if rarity == "N":
            act("Orb of Alchemy", self._reroll_rare(s), {"Orb of Alchemy": 1})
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
            if influenced and any("influence_mod" in m.tags for m, _ in self.pool):
                fkey = ("harvest", self.cleared(s, "R"), "influence_mod")
                if fkey not in self._cache:
                    first = self.add_random(self.cleared(s, "R"), self._tag_weights("influence_mod"))
                    self._cache[fkey] = self.reforge(first) if first else {}
                act("Harvest: reforge with an influence mod", self._cache[fkey],
                    {"Primal Crystallised Lifeforce": 5000, "Sacred Crystallised Lifeforce": 1})
            if not self.is_jewel:
                for ess, mod in self._essences():
                    act(ess, self._essence_outcome(s, mod), {ess: 1})
            act("Exalted Orb", self.add_random(s), {"Exalted Orb": 1})
            act("Orb of Annulment", self.remove_random(s), {"Orb of Annulment": 1})
            act("Orb of Scouring", {self.cleared(s, "N"): 1.0}, {"Orb of Scouring": 1})
            if not has_crafted and not self.is_jewel:
                p, q = self.counts(s)
                # The metamod is itself a crafted mod on the other side, so that side needs a free slot.
                if q < self.limit("R") and any(x in (GOOD, BAD) for i, x in enumerate(st) if self.reqs[i].side == "Prefix"):
                    act("Lock prefixes on the bench, then Orb of Scouring",
                        {self._scour_side(s, "Suffix"): 1.0}, {**_lock_cost(self.base.item_class, p), "Orb of Scouring": 1})
                if p < self.limit("R") and any(x in (GOOD, BAD) for i, x in enumerate(st) if self.reqs[i].side == "Suffix"):
                    act("Lock suffixes on the bench, then Orb of Scouring",
                        {self._scour_side(s, "Prefix"): 1.0}, {**_lock_cost(self.base.item_class, q), "Orb of Scouring": 1})

        # Foulborn currency: like the normal orb, but the lower tiers of every mod can't roll.
        Wf = self._foulborn()
        if rarity == "M":
            p, q = self.counts(s)
            if p < 1 or q < 1:
                act("Foulborn Orb of Augmentation", self.add_random(s, Wf), {"Foulborn Orb of Augmentation": 1})
            act("Foulborn Regal Orb", self.add_random(("R",) + s[1:], Wf), {"Foulborn Regal Orb": 1})
            # Beastcraft an imprint first, so a Regal that misses can be undone.
            act("Imprint (Craicic Croaker), then Regal Orb", self._imprint_regal(s), {
                "Craicic Croaker": 1, ANY_RARE_BEAST: 3, "Regal Orb": 1})
        if rarity == "R":
            act("Foulborn Exalted Orb", self.add_random(s, Wf), {"Foulborn Exalted Orb": 1})

            # Harvest: reforge with a guaranteed mod of one tag.
            for tag, cost in self._harvest_tags():
                fkey = ("harvest", self.cleared(s, "R"), tag)
                if fkey not in self._cache:
                    first = self.add_random(self.cleared(s, "R"), self._tag_weights(tag))
                    self._cache[fkey] = self.reforge(first, self._more_common(tag)) if first else {}
                act(f"Harvest: reforge with a {HARVEST_TAG_NAMES[tag]} mod", self._cache[fkey], cost)
            # Harvest: add a mod of one tag, then remove a random other mod (Maxroll Harvest guide: the
            # removed mod can't be the one just added). Non-influenced items only.
            if not influenced and self.n_mods(s) > 0:
                for tag, cost in self._harvest_tags(augment=True):
                    out: Dist = defaultdict(float)
                    for s1, p1 in self.add_random(s, self._tag_weights(tag)).items():
                        for s2, p2 in (self._remove_other(s, s1) or {s1: 1.0}).items():
                            out[s2] += p1 * p2
                    act(f"Harvest: add a {HARVEST_TAG_NAMES[tag]} mod, remove another", dict(out), cost)

            # Beastcrafting: add a mod to one side and remove a random mod from the other.
            p, q = self.counts(s)
            lim = self.limit("R")
            if p < lim and self._side_has_removable(s, "Suffix") is not None:
                act("Beast: add a prefix, remove a random suffix (Farric Wolf Alpha)",
                    self._swap_side(s, add="Prefix"), {"Farric Wolf Alpha": 1, ANY_RARE_BEAST: 3})
            if q < lim and self._side_has_removable(s, "Prefix") is not None:
                act("Beast: add a suffix, remove a random prefix (Farric Lynx Alpha)",
                    self._swap_side(s, add="Suffix"), {"Farric Lynx Alpha": 1, ANY_RARE_BEAST: 3})

            # Bench "Cannot roll Attack/Caster Modifiers" (a crafted suffix), then an exalt, then remove the craft.
            if not has_crafted and q < lim and self.n_mods(s) < 2 * lim - 1:
                for tag, meta in (("attack", "Cannot roll Attack Modifiers"), ("caster", "Cannot roll Caster Modifiers")):
                    W = self._blocked_weights(tag)
                    if W is None:
                        continue
                    for orb, Wx in (("Exalted Orb", W), ("Foulborn Exalted Orb", self._blocked_weights(tag, foulborn=True))):
                        out: Dist = defaultdict(float)
                        for (r2, st2, jp2, js2), pr in self.add_random((rarity, st, jp, js + 1), Wx).items():
                            out[(r2, st2, jp2, js2 - 1)] += pr
                        act(f"Bench: {meta}, then {orb}, then remove the craft", dict(out),
                            {"Divine Orb": 1, orb: 1, "Orb of Scouring": 1})

            # Eldritch currency on armour with Eldritch implicits: works on one side only (the dominant one).
            if self.base.item_class in ELDRITCH_CLASSES:
                for side, boss in (("Prefix", "Searing Exarch"), ("Suffix", "Eater of Worlds")):
                    tag = f" ({boss} dominant: {side.lower()}es)"
                    act("Eldritch Chaos Orb" + tag, self._eldritch_reroll(s, side), {"Eldritch Chaos Orb": 1})
                    room = (p if side == "Prefix" else q) < lim
                    if room:
                        act("Eldritch Exalted Orb" + tag, self.add_random(s, self._side_weights(side)),
                            {"Eldritch Exalted Orb": 1})
                    act("Eldritch Orb of Annulment" + tag, self._remove_side(s, side), {"Eldritch Orb of Annulment": 1})

            # Hinekora's Lock shows the next result first, so a bad Exalt or Chaos can be skipped.
            for orb, dist in (("Exalted Orb", self.add_random(s)), ("Chaos Orb", self._reroll_rare(s))):
                if dist:
                    keep: Dist = defaultdict(float)
                    used = 0.0
                    good_now = sum(x in (GOOD, FRACTURED, CRAFTED) for x in st)
                    for ns, pr in dist.items():
                        if sum(x in (GOOD, FRACTURED, CRAFTED) for x in ns[1]) > good_now:
                            keep[ns] += pr
                            used += pr
                        else:
                            keep[s] += pr
                    act(f"Hinekora's Lock, then {orb} only if it helps", dict(keep), {"Hinekora's Lock": 1, orb: used})

            # Fracturing Orb: locks one random mod forever (rare, 4+ mods, not influenced).
            if not influenced and FRACTURED not in st and self.n_mods(s) >= 4:
                act("Fracturing Orb", self._fracture(s), {"Fracturing Orb": 1})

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

    def _fossil_combos(self, max_fossils: int = 4, keep: int = 8) -> list[tuple[tuple[str, ...], "Weights"]]:
        """Fossil sets worth trying: the ones that most raise the odds of every requirement at once."""
        if "fossils" in self._cache:
            return self._cache["fossils"]
        fossils = {n: f for n, f in load_fossils().items() if self.prices.has(n)}
        req_tags = set()
        for info in self.reqs:
            for m, _ in self.pool:
                if m.id in info.req.acceptable:
                    req_tags.update(m.tags)
        useful = []
        for name, f in fossils.items():
            boosts = set(f["p"]) & req_tags
            blocks_req = any(t in req_tags and w == 0 for t, w in f["n"].items())
            if boosts and not blocks_req:
                useful.append(name)
        # Fossils that only block junk help too; take the ones that remove the most junk weight.
        blockers = []
        for name, f in fossils.items():
            if name in useful or not f["n"] or any(t in req_tags for t in f["n"]):
                continue
            W = self.weights(_fossil_mult((f,)))
            removed = (self.w0.junk_p + self.w0.junk_s) - (W.junk_p + W.junk_s)
            if removed > 0:
                blockers.append((removed, name))
        useful += [n for _, n in sorted(blockers, reverse=True)[:3]]
        scored = []
        for k in range(1, max_fossils + 1):
            for combo in itertools.combinations(sorted(useful), k):
                W = self.weights(_fossil_mult(tuple(fossils[n] for n in combo)))
                score = 1.0
                for i, info in enumerate(self.reqs):
                    if info.req.bench_only:
                        continue
                    side_total = (W.junk_p if info.side == "Prefix" else W.junk_s) + sum(
                        W.good[j] + W.bad[j] for j, o in enumerate(self.reqs) if o.side == info.side)
                    score *= W.good[i] / side_total if side_total else 0.0
                cost = self.prices.cost({**{f: 1 for f in combo}, RESONATORS[k]: 1}) or float("inf")
                scored.append((score / cost, combo, W))
        scored.sort(key=lambda t: -t[0])
        out = [(c, W) for sc, c, W in scored[:keep] if sc > 0]
        self._cache["fossils"] = out
        return out

    def _tag_weights(self, tag: str) -> "Weights":
        key = ("tagw", tag)
        if key not in self._cache:
            self._cache[key] = self.weights(lambda m: 1.0 if tag in m.tags else 0.0)
        return self._cache[key]

    def _more_common(self, tag: str) -> "Weights":
        """Harvest "<tag> modifiers are more common": x10 on that tag for the rest of the reforge. The game
        gives no number; 10 matches a fossil's "more" and is Craft of Exile's assumption (see docs)."""
        key = ("morew", tag)
        if key not in self._cache:
            self._cache[key] = self.weights(lambda m: HARVEST_MORE_COMMON if tag in m.tags else 1.0)
        return self._cache[key]

    def _side_weights(self, side: str) -> "Weights":
        key = ("sidew", side)
        if key not in self._cache:
            self._cache[key] = self.weights(lambda m: 1.0 if m.affix == side else 0.0)
        return self._cache[key]

    def _foulborn(self) -> "Weights":
        """Foulborn currency adds 75 to the Modifier Tier Rating: on an item without Memory Strands only the
        top K of each mod's T rollable tiers can roll, K = floor(100 (T - 1) / 175) + 1. This gives the
        wiki's kept-tier list 1,1,2,2,3,3,4,5,5,6,6,7,7 for T = 1..13 (PoE wiki, Foulborn currency item;
        Memory Strands). The kept tiers keep their own weights (the wiki lists this as unsettled)."""
        if "foulborn" not in self._cache:
            allowed = self._foulborn_allowed()
            self._cache["foulborn"] = self.weights(lambda m: 1.0 if m.id in allowed else 0.0)
        return self._cache["foulborn"]

    def _foulborn_allowed(self) -> set[str]:
        if "foulborn_ids" not in self._cache:
            groups: dict[tuple[str, str], list[Mod]] = defaultdict(list)
            for m, _ in self.pool:
                groups[(m.group, m.affix)].append(m)
            allowed = set()
            for mods in groups.values():
                mods = sorted(mods, key=lambda m: (m.level, [r[0] for ln in m.lines for r in ranges(ln)]), reverse=True)
                n = 100 * (len(mods) - 1) // FOULBORN_TIER_DENOM + 1
                allowed.update(m.id for m in mods[:n])
            self._cache["foulborn_ids"] = allowed
        return self._cache["foulborn_ids"]

    def _harvest_tags(self, augment: bool = False) -> list[tuple[str, dict[str, float]]]:
        """Harvest tags that at least one requirement mod carries, with their lifeforce cost."""
        key = ("harvest_tags", augment)
        if key not in self._cache:
            req_tags = set()
            for info in self.reqs:
                if not info.req.bench_only:
                    for m, _ in self.pool:
                        if m.id in info.req.acceptable:
                            req_tags.update(m.tags)
            table = HARVEST_AUGMENT if augment else HARVEST_REFORGE
            self._cache[key] = [(t, c) for t, c in table.items() if t in req_tags]
        return self._cache[key]

    def _blocked_weights(self, tag: str, foulborn: bool = False) -> "Weights | None":
        """Weights with every mod of a tag blocked; None when that would block a wanted mod or block nothing."""
        key = ("blocked", tag, foulborn)
        if key not in self._cache:
            needed = any(tag in m.tags for info in self.reqs for m, _ in self.pool if m.id in info.req.acceptable)
            blocks = any(tag in m.tags for m, _ in self.pool)
            W = None
            if not needed and blocks:
                allowed = self._foulborn_allowed() if foulborn else None
                W = self.weights(lambda m: 0.0 if tag in m.tags or (allowed is not None and m.id not in allowed) else 1.0)
            self._cache[key] = W
        return self._cache[key]

    def _eldritch_reroll(self, s: State, side: str) -> Dist:
        """Eldritch Chaos: reroll the mods on one side, keep the other side."""
        key = ("eldritch", s, side)
        if key not in self._cache:
            start = self._scour_side(s, side)
            if start[0] == "N":
                start = ("R",) + start[1:]
            W = self._side_weights(side)
            out: Dist = defaultdict(float)
            layer: Dist = {start: 1.0}
            for k in range(1, 4):
                nxt: Dist = defaultdict(float)
                for st0, pr in layer.items():
                    for ns, q in (self.add_random(st0, W) or {st0: 1.0}).items():
                        nxt[ns] += pr * q
                layer = nxt
                for ns, pr in layer.items():
                    out[ns] += pr * ELDRITCH_SIDE_COUNT[k]
            self._cache[key] = dict(out)
        return self._cache[key]

    def _imprint_regal(self, s: State) -> Dist:
        """Regal with an imprint taken first: keep the result if it added a wanted mod, else restore."""
        out: Dist = defaultdict(float)
        before = sum(x == GOOD for x in s[1])
        for ns, p in self.add_random(("R",) + s[1:]).items():
            if sum(x == GOOD for x in ns[1]) > before:
                out[ns] += p
            else:
                out[s] += p
        return dict(out)

    def _remove_other(self, before: State, after: State) -> Dist:
        """Remove a random mod from `after`, never the one that turned `before` into `after`."""
        rarity, st, jp, js = after
        opts: list[State] = []
        for i, (x0, x) in enumerate(zip(before[1], st)):
            if x in (GOOD, BAD, CRAFTED) and x0 == x:
                opts.append((rarity, _set(st, i, ABSENT), jp, js))
        opts += [(rarity, st, jp - 1, js)] * before[2]
        opts += [(rarity, st, jp, js - 1)] * before[3]
        if not opts:
            return {}
        out: Dist = defaultdict(float)
        for ns in opts:
            out[ns] += 1 / len(opts)
        return dict(out)

    def _side_has_removable(self, s: State, side: str):
        """Some removable mod on this side, or None."""
        _, st, jp, js = s
        if (jp if side == "Prefix" else js) > 0:
            return True
        return next((i for i, x in enumerate(st) if self.reqs[i].side == side and x in (GOOD, BAD, CRAFTED)), None)

    def _remove_side(self, s: State, side: str) -> Dist:
        rarity, st, jp, js = s
        opts: list[State] = []
        for i, x in enumerate(st):
            if self.reqs[i].side == side and x in (GOOD, BAD, CRAFTED):
                opts.append((rarity, _set(st, i, ABSENT), jp, js))
        if side == "Prefix":
            opts += [(rarity, st, jp - 1, js)] * jp
        else:
            opts += [(rarity, st, jp, js - 1)] * js
        if not opts:
            return {}
        out: Dist = defaultdict(float)
        for ns in opts:
            out[ns] += 1 / len(opts)
        return dict(out)

    def _swap_side(self, s: State, add: str) -> Dist:
        remove = "Suffix" if add == "Prefix" else "Prefix"
        out: Dist = defaultdict(float)
        W = self._side_weights(add)
        for s1, p1 in self._remove_side(s, remove).items():
            for s2, p2 in (self.add_random(s1, W) or {s1: 1.0}).items():
                out[s2] += p1 * p2
        return dict(out)

    def _fracture(self, s: State) -> Dist:
        """A random non-crafted mod becomes fractured. Fracturing anything unwanted ruins the base."""
        rarity, st, jp, js = s
        n = sum(1 for x in st if x in (GOOD, BAD)) + jp + js
        if n == 0:
            return {}
        out: Dist = defaultdict(float)
        for i, x in enumerate(st):
            if x == GOOD:
                out[(rarity, _set(st, i, FRACTURED), jp, js)] += 1 / n
            elif x == BAD:
                out[DEAD] += 1 / n
        if jp + js:
            out[DEAD] += (jp + js) / n
        return dict(out)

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
        return self.reforge({("R", st, jp, js): 1.0})

    def _reroll_rare(self, s: State) -> Dist:
        key = ("reroll", self.cleared(s, "R"))
        if key not in self._cache:
            self._cache[key] = self.reforge({self.cleared(s, "R"): 1.0})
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


def _lock_cost(item_class: str, locked: int = 3) -> dict[str, float]:
    """Bench cost of "Prefix/Suffix Modifiers cannot be changed" (PoE wiki, Crafting Bench page, 3.30 costs).
    3.30 added "1/2 Prefix (Suffix) Modifier(s) cannot be changed" for 1/2 Divine Orbs; we read them as
    covering an item with that many mods on the side (a guess)."""
    if locked in (1, 2):
        return {"Divine Orb": locked}
    if item_class in WEAPON_CLASSES:
        return {"Divine Orb": 4, "Sacred Orb": 1}
    if item_class in JEWELLERY_CLASSES:
        return {"Divine Orb": 4, "Exalted Orb": 8}
    return {"Divine Orb": 4, "Blessed Orb": 4}


ELDRITCH_CLASSES = {"Body Armour", "Helmet", "Gloves", "Boots"}
ELDRITCH_SIDE_COUNT = {1: 1 / 3, 2: 1 / 3, 3: 1 / 3}  # mods an Eldritch Chaos Orb rolls on its side (a guess)
INFLUENCE_EXALTS = {"shaper": "Shaper's Exalted Orb", "elder": "Elder's Exalted Orb",
                    "crusader": "Crusader's Exalted Orb", "redeemer": "Redeemer's Exalted Orb",
                    "hunter": "Hunter's Exalted Orb", "warlord": "Warlord's Exalted Orb"}
DEAD: State = ("X", (), 0, 0)  # a base ruined by fracturing the wrong mod; only "buy a new base" is left
ANY_RARE_BEAST = "Any rare beast"
FOULBORN_TIER_DENOM = 175  # 100 + the 75 Modifier Tier Rating a Foulborn orb adds (no Memory Strands)
HARVEST_MORE_COMMON = 10.0  # assumed; see _more_common

# Harvest tag -> PoB mod tag, and lifeforce costs (PoEDB Horticrafting, 3.30).
HARVEST_TAG_NAMES = {
    "fire": "Fire", "cold": "Cold", "lightning": "Lightning", "physical": "Physical", "life": "Life",
    "defences": "Defence", "chaos": "Chaos", "attack": "Attack", "caster": "Caster", "speed": "Speed",
    "critical": "Critical", "minion": "Minion", "elemental": "Elemental", "attribute": "Attribute",
    "mana": "Mana", "drop": "Drop",
}
_W, _V, _P, _R, _S = ("Wild Crystallised Lifeforce", "Vivid Crystallised Lifeforce", "Primal Crystallised Lifeforce",
                      "Crystallised Rancour", "Sacred Crystallised Lifeforce")
HARVEST_REFORGE: dict[str, dict[str, float]] = {
    "fire": {_W: 50}, "cold": {_V: 50}, "lightning": {_P: 50}, "physical": {_V: 50}, "life": {_W: 75},
    "defences": {_P: 75}, "chaos": {_V: 100}, "attack": {_W: 75}, "caster": {_P: 75}, "speed": {_V: 150},
    "critical": {_P: 150}, "minion": {_P: 200, _R: 3}, "elemental": {_W: 200, _R: 1},
    "attribute": {_V: 200, _R: 2}, "mana": {_P: 200, _R: 2}, "drop": {_V: 200, _R: 1},
}
HARVEST_AUGMENT: dict[str, dict[str, float]] = {
    "fire": {_W: 15000, _S: 1}, "cold": {_V: 15000, _S: 1}, "lightning": {_P: 15000, _S: 1},
    "physical": {_V: 15000, _S: 1}, "life": {_W: 17500, _S: 1}, "defences": {_P: 17500, _S: 1},
    "chaos": {_V: 17500, _S: 1}, "attack": {_W: 17500, _S: 1}, "caster": {_P: 17500, _S: 1},
    "speed": {_V: 20000, _S: 1}, "critical": {_P: 20000, _S: 1},
}

RESONATORS = {1: "Primitive Chaotic Resonator", 2: "Potent Chaotic Resonator", 3: "Powerful Chaotic Resonator",
              4: "Prime Chaotic Resonator"}


@lru_cache(maxsize=1)
def load_fossils() -> dict[str, dict]:
    path = Path(__file__).parent / "data" / "fossils.json"
    data = json.loads(path.read_text())
    return {k: v for k, v in data.items() if not k.startswith("_")}


def _fossil_mult(fossils: tuple[dict, ...]):
    """Weight multiplier for a mod under a set of fossils: each matching tag multiplies by weight/100."""
    def mult(m) -> float:
        x = 1.0
        for f in fossils:
            for t in m.tags:
                if t in f["n"]:
                    x *= f["n"][t] / 100
                if t in f["p"]:
                    x *= f["p"][t] / 100
        return x
    return mult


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
        if name == ANY_RARE_BEAST:  # filler beasts for a recipe; poe.ninja lists most at about 1c
            return 1.0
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


class InfluenceRoute:
    """Craft on a base with no influence, then use a Shaper/Elder/Conqueror exalt to add the influence
    and one of its mods. States are ("plain", state) before the exalt and ("infl", state) after."""

    def __init__(self, plain: CraftModel, infl: CraftModel, influence: str):
        self.plain, self.infl = plain, infl
        self.exalt = INFLUENCE_EXALTS[influence]
        self._cache: dict = {}

    def start_state(self):
        return ("plain", self.plain.start_state())

    def is_goal(self, s) -> bool:
        phase, x = s
        return (self.plain if phase == "plain" else self.infl).is_goal(x)

    def describe(self, s) -> str:
        phase, x = s
        if phase == "plain":
            return "No influence yet: " + self.plain.describe(x)
        return self.infl.describe(x)

    def actions(self, s) -> list[Action]:
        if s in self._cache:
            return self._cache[s]
        phase, x = s
        model = self.plain if phase == "plain" else self.infl
        out = [Action(a.name, a.cost, {(phase, ns): p for ns, p in a.outcomes.items()}, a.currency)
               for a in model.actions(x)]
        if phase == "plain" and x != DEAD and x[0] == "R" and FRACTURED not in x[1]:
            dist = self.infl.add_random(x, self.infl._tag_weights("influence_mod"))
            cost = self.infl.prices.cost({self.exalt: 1})
            if dist and cost is not None:
                out.append(Action(self.exalt, cost, {("infl", ns): p for ns, p in dist.items()}, {self.exalt: 1}))
        self._cache[s] = out
        return out
