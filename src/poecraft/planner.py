"""Plan one item end to end: match its lines, pick starting bases, solve, and report.

Shared by the command line (`poecraft plan`) and the web page (`poecraft.craftweb`).
"""

from __future__ import annotations

import json
import urllib.parse
from dataclasses import dataclass, field, replace
from typing import Callable

from .craftmodel import CraftModel, InfluenceRoute, PriceBook
from .gamedata import GameData
from .itemtext import ParsedItem
from .prices import base_options
from .requirements import MatchResult, match_item
from .solver import Infeasible, Plan, q_values, solve
from .trade import build_query

PLAIN_BASE_GUESS = 5.0  # chaos, for a plain base poe.ninja doesn't list


@dataclass
class PlanReport:
    item: ParsedItem
    match: MatchResult
    league: str
    prices_source: str
    prices_as_of: str
    divine: float | None
    trade_link: str
    book: PriceBook
    plan: Plan | None = None
    notes: list[str] = field(default_factory=list)
    error: str | None = None

    # ----- views -----------------------------------------------------------
    def requirements(self) -> list[dict]:
        side_total = {"Prefix": 0.0, "Suffix": 0.0}
        for m, w in self.match.pool:
            side_total[m.affix] = side_total.get(m.affix, 0.0) + w
        out = []
        for r in self.match.requirements:
            w = sum(wt for m, wt in self.match.pool if m.id in r.acceptable)
            out.append({"side": r.affix, "line": r.label, "bench": r.bench_only, "weight": w,
                        "sideWeight": side_total.get(r.affix, 0.0)})
        return out

    def usage(self) -> list[dict]:
        p = self.plan
        if p is None:
            return []
        rows = []
        for name, count in p.usage.items():
            if count < 0.01:
                continue
            unit = p.base_price if name == "base" else (self.book.price(name) or 0.0)
            rows.append({"name": "Bases bought" if name == "base" else name, "count": count, "chaos": count * unit})
        return sorted(rows, key=lambda r: -r["chaos"])

    def steps(self, n: int = 12) -> list[dict]:
        p = self.plan
        if p is None:
            return []
        rows = sorted(p.visits.items(), key=lambda t: -t[1])[:n]
        return [{"state": p.model.describe(s), "action": p.policy[s].name, "times": v} for s, v in rows]

    def alternatives(self, n: int = 5) -> list[dict]:
        p = self.plan
        if p is None:
            return []
        return [{"action": a, "chaos": v + p.base_price} for a, v in q_values(p, p.model.start_state())[:n]]

    def to_dict(self) -> dict:
        p = self.plan
        return {
            "name": self.item.name,
            "base": self.match.base.name,
            "itemLevel": self.item.item_level,
            "influences": list(self.match.influences),
            "league": self.league,
            "pricesSource": self.prices_source,
            "pricesAsOf": self.prices_as_of,
            "divine": self.divine,
            "tradeLink": self.trade_link,
            "requirements": self.requirements(),
            "unmatched": list(self.match.unmatched),
            "notes": self.notes,
            "error": self.error,
            "plan": None if p is None else {
                "start": p.start_label,
                "basePrice": p.base_price,
                "expectedCost": p.expected_cost,
                "usage": self.usage(),
                "steps": self.steps(),
                "alternatives": self.alternatives(),
            },
        }


def min_item_level(match: MatchResult) -> int:
    """Lowest item level at which every requirement can still roll at an acceptable tier."""
    need = 1
    for r in match.requirements:
        if r.bench_only:
            continue
        lv = [m.level for m, _ in match.pool if m.id in r.acceptable]
        need = max(need, min(lv) if lv else r.matched.level)
    return need


def plan_item(item: ParsedItem, data: GameData, snap: dict, *, league: str | None = None, slack: int = 0,
              allow_missing: int = 0, base_price: float | None = None, bench_default: float = 5.0,
              progress: Callable[[str], None] | None = None) -> PlanReport:
    say = progress or (lambda msg: None)
    match = match_item(item, data, slack=slack)
    league = league or snap.get("league", "Standard")
    book = PriceBook(snap["currency"], bench_default=bench_default)
    q = build_query(match)
    link = (f"https://www.pathofexile.com/trade/search/{urllib.parse.quote(league)}"
            f"?q={urllib.parse.quote(json.dumps(q, separators=(',', ':')))}")
    rep = PlanReport(item, match, league, snap.get("source", "?"), snap.get("fetched_utc", "?"),
                     snap["currency"].get("Divine Orb"), link, book)

    need = min_item_level(match)
    options = base_options(snap, match.base.name, need, match.influences)
    if base_price is not None:
        options = [(item.item_level or 86, base_price)]
    if not options and not match.influences:
        # poe.ninja lists few plain bases; a white base at a usable item level is cheap on trade.
        options = [(min(max(need, item.item_level or 0, 1), 86), PLAIN_BASE_GUESS)]
        rep.notes.append(f"No listed price for a {match.base.name} at item level {need}+; assuming "
                         f"{PLAIN_BASE_GUESS:.0f}c for the base.")
    elif not options and len(match.influences) != 1:
        rep.error = (f"No price for a {match.base.name} base with {'/'.join(match.influences)} influence at item "
                     f"level {need}+. Set the base price yourself.")
        return rep

    best: Plan | None = None
    seen = set()
    for ilvl, price in options:
        if (price, min(ilvl, 86)) in seen:
            continue
        seen.add((price, min(ilvl, 86)))
        say(f"Solving from a {match.base.name} at item level {ilvl}")
        m = match_item(item, data, ilvl=ilvl, slack=slack)
        try:
            plan = solve(CraftModel(data, m, book, allow_missing=allow_missing), price,
                         f"white {match.base.name} ilvl {ilvl}")
        except Infeasible:
            continue
        if best is None or plan.expected_cost < best.expected_cost:
            best = plan
    # One influence: also try a plain base plus a Shaper/Elder/Conqueror exalt.
    if len(match.influences) == 1 and base_price is None:
        infl = match.influences[0]
        plain = base_options(snap, match.base.name, need, ())
        if not plain:
            plain = [(max(need, 86), PLAIN_BASE_GUESS)]
            rep.notes.append(f"No price for a plain {match.base.name}; assuming {PLAIN_BASE_GUESS:.0f}c for the "
                             f"route that adds the influence with an exalt.")
        seen = set()
        for ilvl, price in plain:
            if (price, min(ilvl, 86)) in seen:
                continue
            seen.add((price, min(ilvl, 86)))
            say(f"Solving from a plain {match.base.name} at item level {ilvl}, adding {infl} influence")
            m = match_item(item, data, ilvl=ilvl, slack=slack)
            plain_m = replace(m, influences=(), pool=data.mod_pool(m.base, m.item_level, (), m.extra_tags))
            route = InfluenceRoute(CraftModel(data, plain_m, book, allow_missing=allow_missing),
                                   CraftModel(data, m, book, allow_missing=allow_missing), infl)
            try:
                plan = solve(route, price, f"white {match.base.name} ilvl {ilvl} (no influence)")
            except Infeasible:
                continue
            if best is None or plan.expected_cost < best.expected_cost:
                best = plan
    rep.plan = best
    if best is None:
        rep.error = "Can't be crafted with the methods modeled so far."
    assumed = sorted(n for n in book.missing if n.startswith("Bench:"))
    if assumed:
        rep.notes.append(f"Assumed {bench_default:g}c for bench crafts without a known cost: {', '.join(assumed)}")
    return rep
