"""Turn PoB's what-if numbers into a short, cost-ordered list of suggested changes."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Callable

from ..pobcalc import PobCalc
from .goals import GOALS, Goal, problems, rel, score
from .prices import Prices

# Stats shown with every suggestion, as % change.
SHOWN = ("DPS", "TotalEHP", "Life", "EnergyShield", "SecondMinimalMaximumHitTaken", "ChaosResist")
MIN_GAIN = 0.005  # ignore changes under 0.5% on the goal


@dataclass
class Suggestion:
    kind: str            # passive_add | passive_refund | passive_swap | gem_swap | unique
    title: str
    detail: str
    cost_chaos: float    # market cost; passives are 0 (refunds cost Orbs of Regret)
    points: int          # passive points spent (+) or freed (-)
    score: float         # goal score, as a fraction (0.03 = +3%)
    changes: dict[str, float]  # stat -> relative change
    after: dict[str, float]    # stat -> new absolute value
    warnings: list[str] = field(default_factory=list)
    cost_note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Report:
    build: dict
    goal: str
    league: str
    prices_as_of: str
    divine_chaos: float
    base: dict[str, float]
    suggestions: list[Suggestion]
    supports: list[dict]
    notes: list[str]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["suggestions"] = [s.to_dict() for s in self.suggestions]
        return d


def _changes(new: dict, base: dict) -> dict[str, float]:
    return {k: rel(new, base, k) for k in SHOWN if k in base or k in new}


def _after(new: dict) -> dict[str, float]:
    return {k: new[k] for k in SHOWN if k in new}


def _fmt_pct(x: float) -> str:
    return f"{x * 100:+.1f}%"


class Advisor:
    """Scores changes for one loaded build. PoB's raw what-if results are cached per loadout,
    so switching goals re-ranks instantly without recalculating."""

    def __init__(self, pob: PobCalc, prices: Prices):
        self.pob = pob
        self.prices = prices
        self._raw: dict[tuple, dict] = {}

    def load(self, xml: str) -> dict:
        self._raw.clear()
        return self.pob.load(xml)

    def _cached(self, key: tuple, fn: Callable[[], dict]) -> dict:
        if key not in self._raw:
            self._raw[key] = fn()
        return self._raw[key]

    def advise(self, goal_key: str, *, loadout: str | None = None, max_dist: int = 3,
               include_uniques: bool = True, progress: Callable[[str], None] | None = None) -> Report:
        goal = GOALS[goal_key]
        say = progress or (lambda _msg: None)
        info = self.pob.set_loadout(loadout) if loadout else self.pob.info()
        lo = info.get("activeLoadout") or ""
        base = info["stats"]
        notes: list[str] = []
        out: list[Suggestion] = []

        say("Scoring passive tree changes")
        tree = self._cached(("tree", lo, max_dist), lambda: self.pob.passives(max_dist=max_dist))
        out += self._passives(goal, tree, lo)

        say("Scoring support gems")
        gems = self._cached(("gems", lo), self.pob.gems)
        gem_sugs, supports = self._gems(goal, gems)
        out += gem_sugs

        if include_uniques:
            say("Scoring unique items you could buy")
            names = [n for n, c in self.prices.uniques.items() if c is not None]
            if names:
                res = self._cached(("uniques", lo, self.prices.fetched_utc), lambda: self.pob.uniques(names))
                out += self._uniques(goal, res)
            else:
                notes.append("No unique item prices available, so items to buy are not included.")

        if not base.get("DPS"):
            notes.append("PoB shows 0 damage for this loadout, so damage changes can't be scored. "
                         "Check the main skill and that skills are ticked for Full DPS in PoB.")
        out.sort(key=lambda s: (round(s.cost_chaos, 1), -s.score))
        return Report(
            build={k: info.get(k) for k in ("className", "ascendancy", "level", "mainSkill", "activeLoadout",
                                            "itemSetTitle", "skillSetTitle", "treeTitle", "pointsUsed")},
            goal=goal.key, league=self.prices.league, prices_as_of=self.prices.fetched_utc,
            divine_chaos=self.prices.divine_chaos, base=_after(base), suggestions=out,
            supports=supports, notes=notes,
        )

    # -- passives -------------------------------------------------------------
    def _passives(self, goal: Goal, tree: dict, lo: str) -> list[Suggestion]:
        base = tree["base"]
        adds, refunds = [], []
        for c in tree["candidates"]:
            s = score(goal, c["stats"], base)
            c["_score"] = s
            (adds if c["kind"] == "add" else refunds).append(c)

        out: list[Suggestion] = []
        # Best additions, judged per point spent; collapse look-alike nodes.
        adds = [c for c in adds if c["_score"] >= MIN_GAIN and not problems(goal, c["stats"], base)]
        adds.sort(key=lambda c: -c["_score"] / c["points"])
        seen: dict[tuple, int] = {}
        best_adds = []
        for c in adds:
            key = (c["name"], c["points"], round(c["_score"], 3))
            if key in seen:
                best_adds[seen[key]]["_similar"] = best_adds[seen[key]].get("_similar", 0) + 1
                continue
            seen[key] = len(best_adds)
            best_adds.append(c)
        for c in best_adds[:8]:
            via = f" via {', '.join(c['via'])}" if c["via"] else ""
            similar = f" ({c['_similar'] + 1} similar spots)" if c.get("_similar") else ""
            out.append(Suggestion(
                kind="passive_add", title=f"Allocate {c['name']}{similar}",
                detail=f"{c['nodeType']} node, {c['points']} point{'s' if c['points'] > 1 else ''}{via}. "
                       f"{_fmt_pct(c['_score'] / c['points'])} per point. Needs unspent points, or pair it with a refund below.",
                cost_chaos=0.0, points=c["points"], score=c["_score"],
                changes=_changes(c["stats"], base), after=_after(c["stats"])))

        # Refunds that cost (almost) nothing toward the goal: points you can move.
        cheap = [c for c in refunds if c["_score"] > -MIN_GAIN / 2 and not problems(goal, c["stats"], base)]
        cheap.sort(key=lambda c: (c["_score"] / c["points"], -c["points"]), reverse=True)
        dead = [c for c in cheap if all(v > -MIN_GAIN for v in _changes(c["stats"], base).values())]
        for c in dead[:5]:
            via = f" (and {', '.join(c['via'])})" if c["via"] else ""
            out.append(Suggestion(
                kind="passive_refund", title=f"Refund {c['name']}",
                detail=f"Frees {c['points']} point{'s' if c['points'] > 1 else ''}{via}. PoB shows under 0.5% loss in damage, effective HP, "
                       "life and max hit, so these points are close to free (check for utility PoB can't see).",
                cost_chaos=c["points"] * self.prices.regret_chaos, cost_note=f"{c['points']} Orb of Regret",
                points=-c["points"], score=c["_score"], changes=_changes(c["stats"], base),
                after=_after(c["stats"]), warnings=problems(goal, c["stats"], base)))

        # Swaps: move points from the cheapest refunds to the best additions; verify each pair in PoB.
        pairs = []
        for r in cheap[:6]:
            for a in best_adds[:6]:
                if a["points"] <= r["points"] and not set(a["nodeIds"]) & set(r["nodeIds"]):
                    pairs.append((r, a))
        if pairs:
            combos = [{"add": a["nodeIds"], "remove": r["nodeIds"]} for r, a in pairs]
            key = ("combos", lo, tuple((tuple(c["add"]), tuple(c["remove"])) for c in combos))
            res = self._cached(key, lambda: self.pob.tree_combos(combos))
            scored = []
            for (r, a), stats in zip(pairs, res["results"]):
                s = score(goal, stats, base)
                if s >= MIN_GAIN and not problems(goal, stats, base):
                    scored.append((s, r, a, stats))
            scored.sort(key=lambda t: -t[0])
            used_r, used_a = set(), set()
            for s, r, a, stats in scored:
                if r["id"] in used_r or a["id"] in used_a:
                    continue
                used_r.add(r["id"]); used_a.add(a["id"])
                out.append(Suggestion(
                    kind="passive_swap", title=f"Move {a['points']} point{'s' if a['points'] > 1 else ''}: {r['name']} to {a['name']}",
                    detail=f"Refund {r['name']}" + (f" (and {', '.join(r['via'])})" if r["via"] else "")
                           + f", allocate {a['name']}" + (f" via {', '.join(a['via'])}" if a["via"] else "") + ".",
                    cost_chaos=r["points"] * self.prices.regret_chaos, cost_note=f"{r['points']} Orb of Regret",
                    points=a["points"] - r["points"], score=s, changes=_changes(stats, base), after=_after(stats)))
                if len(used_r) >= 5:
                    break
        return out

    # -- gems -----------------------------------------------------------------
    def _gems(self, goal: Goal, gems: dict) -> tuple[list[Suggestion], list[dict]]:
        base = gems["base"]
        out: list[Suggestion] = []
        supports: list[dict] = []
        for g in gems["groups"]:
            for cur in g["current"]:
                supports.append({"group": g["activeSkill"], "name": cur["name"], "level": cur["level"],
                                 "quality": cur["quality"],
                                 "worth": -score(goal, cur["without"], base)})
            ranked = []
            for sw in g["swaps"]:
                s = score(goal, sw["stats"], base)
                if s >= MIN_GAIN and not problems(goal, sw["stats"], base):
                    ranked.append((s, sw))
            ranked.sort(key=lambda t: -t[0])
            for s, sw in ranked[:5]:
                price = self.prices.gem(sw["name"])
                out.append(Suggestion(
                    kind="gem_swap", title=f"{sw['replaces']} to {sw['name']} in {g['activeSkill']}",
                    detail=f"Swap your weakest support for {sw['name']} (level {sw['level']}, 20% quality).",
                    cost_chaos=price if price is not None else 0.0,
                    cost_note="" if price is not None else "price unknown",
                    points=0, score=s, changes=_changes(sw["stats"], base), after=_after(sw["stats"])))
        return out, supports

    # -- uniques --------------------------------------------------------------
    def _uniques(self, goal: Goal, res: dict) -> list[Suggestion]:
        base = res["base"]
        best: dict[str, tuple[float, dict]] = {}
        for c in res["candidates"]:
            s = score(goal, c["stats"], base)
            if s < MIN_GAIN or problems(goal, c["stats"], base):
                continue
            if c["name"] not in best or s > best[c["name"]][0]:
                best[c["name"]] = (s, c)
        ranked = sorted(best.values(), key=lambda t: -t[0])[:12]
        out = []
        for s, c in ranked:
            price = self.prices.unique(c["name"]) or 0.0
            out.append(Suggestion(
                kind="unique", title=f"Buy {c['name']} for {c['slot']}",
                detail=f"Replaces {c['replaces'] or 'an empty slot'}. Scored with PoB's default roll for this unique.",
                cost_chaos=price, points=0, score=s, changes=_changes(c["stats"], base), after=_after(c["stats"])))
        return out
