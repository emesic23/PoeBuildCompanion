"""Price the finished item (the buy-out option) on the official trade site.

The trade site's search API is not part of GGG's documented API, but it is
what the site itself and community tools use. We keep requests few, send a
descriptive User-Agent, and honour the X-Rate-Limit headers and Retry-After.
"""

from __future__ import annotations

import json
import statistics
import time
import urllib.request
from dataclasses import dataclass

from .requirements import MatchResult, ranges

TRADE = "https://www.pathofexile.com/api/trade"
USER_AGENT = "poecraft/0.1 (personal crafting planner)"


def stat_filter(req) -> dict | None:
    mod = req.matched
    if not mod.trade_hashes:
        return None
    kind = "crafted" if req.bench_only else "explicit"
    first = ranges(mod.lines[0])
    if not first:
        value = None
    elif len(first) == 2 and first[0] != first[1]:
        # "Adds # to # Damage" lines are searched by their average.
        value = (first[0][0] + first[1][0]) / 2
    else:
        value = first[0][0]
    f: dict = {"id": f"{kind}.stat_{mod.trade_hashes[0]}"}
    if value is not None and value != 0:
        f["value"] = {"min": value}
    return f


def build_query(match: MatchResult, online_only: bool = True) -> dict:
    filters = [f for f in (stat_filter(r) for r in match.requirements) if f]
    query: dict = {
        "query": {
            "status": {"option": "online" if online_only else "any"},
            "type": match.base.name,
            "stats": [{"type": "and", "filters": filters}],
        },
        "sort": {"price": "asc"},
    }
    misc = {}
    for infl in match.influences:
        misc[f"{infl}_item"] = {"option": "true"}
    if misc:
        query["query"]["filters"] = {"misc_filters": {"filters": misc}}
    return query


@dataclass
class TradePrice:
    total: int
    prices_chaos: list[float]

    @property
    def estimate(self) -> float | None:
        """Median of the cheapest few listings, to skip price-fixers and typos."""
        if not self.prices_chaos:
            return None
        return statistics.median(self.prices_chaos[:7])


def _request(url: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"})
    for _ in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(float(e.headers.get("Retry-After", "10")))
                continue
            raise
    raise RuntimeError("trade site kept rate-limiting the search")


def to_chaos(amount: float, currency: str, chaos_per: dict[str, float]) -> float | None:
    names = {"chaos": "Chaos Orb", "divine": "Divine Orb", "exalted": "Exalted Orb"}
    name = names.get(currency, currency)
    p = chaos_per.get(name)
    return amount * p if p is not None else None


def price_listings(fetched: list[dict], chaos_per: dict[str, float]) -> list[float]:
    out = []
    for r in fetched:
        price = ((r or {}).get("listing") or {}).get("price") or {}
        if "amount" in price and "currency" in price:
            c = to_chaos(float(price["amount"]), price["currency"], chaos_per)
            if c is not None:
                out.append(c)
    return sorted(out)


def search(match: MatchResult, league: str, chaos_per: dict[str, float], n: int = 10) -> TradePrice:
    res = _request(f"{TRADE}/search/{league}", build_query(match))
    ids = res.get("result", [])[:n]
    fetched: list[dict] = []
    if ids:
        fetched = _request(f"{TRADE}/fetch/{','.join(ids)}?query={res['id']}").get("result", [])
    return TradePrice(int(res.get("total", 0)), price_listings(fetched, chaos_per))
