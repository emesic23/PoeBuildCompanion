"""Command line: list a build's items, and plan the cheapest way to get one.

    poecraft items  --build <PoB code | pobb.in link | build.xml>
    poecraft plan   --build <...> --item 3          (an item number from `items`)
    poecraft plan   --item-file my_item.txt         (item text copied from PoB or the game)
    poecraft prices --league Covens --out prices.json
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
from pathlib import Path

from . import pob
from dataclasses import replace

from .craftmodel import INFLUENCE_EXALTS, CraftModel, InfluenceRoute, PriceBook
from .gamedata import default_cache_dir, load_gamedata
from .itemtext import parse_item_text
from .prices import base_options, fetch_snapshot, load_snapshot
from .requirements import match_item
from .solver import Infeasible, Plan, q_values, solve
from .trade import build_query


PLAIN_BASE_GUESS = 5.0  # chaos, for a non-influenced base poe.ninja doesn't list


def _fmt(c: float, divine: float | None) -> str:
    if divine and c >= divine:
        return f"{c:,.0f}c ({c / divine:,.1f} div)"
    return f"{c:,.1f}c"


def _rare_items(build: pob.Build) -> list[pob.BuildItem]:
    return [i for i in build.equipped if i.rarity == "RARE"]


def cmd_items(args) -> int:
    build = pob.parse_build(pob.load_build_xml(args.build))
    print(build.summary)
    for n, it in enumerate(_rare_items(build), 1):
        print(f"{n:3}. {', '.join(it.slots):28} {it.title}")
    return 0


def cmd_prices(args) -> int:
    snap = fetch_snapshot(args.league)
    Path(args.out).write_text(json.dumps(snap, indent=1))
    print(f"saved {len(snap['currency'])} currency and {len(snap['bases'])} base prices for {snap['league']} to {args.out}")
    return 0


def _item_text(args) -> str:
    if args.item_file:
        return Path(args.item_file).read_text()
    build = pob.parse_build(pob.load_build_xml(args.build))
    items = _rare_items(build)
    if not args.item or not 1 <= args.item <= len(items):
        raise SystemExit(f"pick an item with --item 1..{len(items)} (see `poecraft items`)")
    return items[args.item - 1].text


def _min_ilvl(match) -> int:
    """Lowest item level at which every requirement can still roll at an acceptable tier."""
    need = 1
    for r in match.requirements:
        if r.bench_only:
            continue
        lv = [m.level for m, _ in match.pool if m.id in r.acceptable]
        need = max(need, min(lv) if lv else r.matched.level)
    return need


def cmd_plan(args) -> int:
    data = load_gamedata(Path(args.cache) if args.cache else None)
    item = parse_item_text(_item_text(args), data)
    match = match_item(item, data, slack=args.slack)
    snap = load_snapshot(Path(args.prices) if args.prices else None, args.league, Path(args.cache or default_cache_dir()))
    league = args.league or snap.get("league", "Standard")
    divine = snap["currency"].get("Divine Orb")
    book = PriceBook(snap["currency"], bench_default=args.bench_default)

    print(f"Target: {item.name} ({match.base.name}, item level {item.item_level or '?'}"
          f"{', ' + '/'.join(match.influences) if match.influences else ''})")
    print(f"Prices: {snap.get('source', '?')}, {league}, {snap.get('fetched_utc', '?')}")
    print("\nRequirements (this tier or better):")
    side_total = {"Prefix": 0, "Suffix": 0}
    for m, w in match.pool:
        side_total[m.affix] += w
    for r in match.requirements:
        w = sum(wt for m, wt in match.pool if m.id in r.acceptable)
        how = "bench craft" if r.bench_only else f"weight {w:,} of {side_total[r.affix]:,}"
        print(f"  {r.affix[0]}  {r.label:60.60}  ({how})")
    for line in match.unmatched:
        print(f"  ?  {line}  (no rollable mod found; ignored)")

    q = build_query(match)
    link = f"https://www.pathofexile.com/trade/search/{urllib.parse.quote(league)}?q={urllib.parse.quote(json.dumps(q, separators=(',', ':')))}"
    print("\nBuy it: " + (_fmt(args.buy_price, divine) + " (your price)" if args.buy_price is not None else "not priced yet"))
    print(f"  Trade search: {link}")

    # Starting bases: every listed white base of this type at a usable item level.
    need = _min_ilvl(match)
    options = base_options(snap, match.base.name, need, match.influences)
    if args.base_price is not None:
        options = [(item.item_level or 86, args.base_price)]
    if not options and not match.influences:
        # poe.ninja lists few plain bases; a white base at a usable item level is cheap on trade.
        ilvl = max(need, item.item_level or 0, 1)
        options = [(min(ilvl, 86), PLAIN_BASE_GUESS)]
        print(f"\nNo listed price for a {match.base.name} at item level {need}+; assuming {PLAIN_BASE_GUESS:.0f}c "
              f"(pass --base-price to set it).")
    elif not options and len(match.influences) != 1:
        print(f"\nNo price for a {match.base.name} base with {'/'.join(match.influences)} influence at item level "
              f"{need}+; pass --base-price.")
        return 1

    best: Plan | None = None
    best_ilvl = 0
    seen_prices = set()
    for ilvl, price in options:
        if (price, min(ilvl, 86)) in seen_prices:
            continue
        seen_prices.add((price, min(ilvl, 86)))
        m = match_item(item, data, ilvl=ilvl, slack=args.slack)
        model = CraftModel(data, m, book, allow_missing=args.allow_missing)
        try:
            plan = solve(model, price, f"white {match.base.name} ilvl {ilvl}")
        except Infeasible:
            continue
        if best is None or plan.expected_cost < best.expected_cost:
            best, best_ilvl = plan, ilvl
    # One influence: also try a plain base plus a Shaper/Elder/Conqueror exalt.
    if len(match.influences) == 1 and args.base_price is None:
        infl = match.influences[0]
        seen_prices = set()
        plain = base_options(snap, match.base.name, need, ())
        if not plain:  # poe.ninja rarely lists plain bases; they are cheap
            plain = [(max(need, 86), PLAIN_BASE_GUESS)]
            print(f"\nNo price for a plain {match.base.name}; assuming {PLAIN_BASE_GUESS:.0f}c for the no-influence route.")
        for ilvl, price in plain:
            if (price, min(ilvl, 86)) in seen_prices:
                continue
            seen_prices.add((price, min(ilvl, 86)))
            m = match_item(item, data, ilvl=ilvl, slack=args.slack)
            plain_m = replace(m, influences=(), pool=data.mod_pool(m.base, m.item_level, (), m.extra_tags))
            route = InfluenceRoute(CraftModel(data, plain_m, book, allow_missing=args.allow_missing),
                                   CraftModel(data, m, book, allow_missing=args.allow_missing), infl)
            try:
                plan = solve(route, price, f"white {match.base.name} ilvl {ilvl} (no influence)")
            except Infeasible:
                continue
            if best is None or plan.expected_cost < best.expected_cost:
                best, best_ilvl = plan, ilvl
    if best is None:
        print("\nCan't be crafted with the methods modeled so far (see README).")
        return 0

    _print_plan(best, divine, book)
    if args.buy_price is not None:
        verdict = "Buy it" if args.buy_price <= best.expected_cost else "Craft it"
        print(f"\nVerdict: {verdict} ({_fmt(args.buy_price, divine)} to buy vs about {_fmt(best.expected_cost, divine)} to craft).")
    return 0


def _print_plan(plan: Plan, divine: float | None, book: PriceBook) -> None:
    model = plan.model
    print(f"\nCheapest craft found: start from a {plan.start_label} ({_fmt(plan.base_price, divine)})")
    print(f"  Expected total cost: {_fmt(plan.expected_cost, divine)}")
    def spend(t: tuple[str, float]) -> float:
        unit = plan.base_price if t[0] == "base" else (book.price(t[0]) or 0.0)
        return t[1] * unit

    used = sorted(((n, c) for n, c in plan.usage.items() if c >= 0.01), key=spend, reverse=True)
    print("  Expected currency used:")
    for name, count in used:
        label = "bases bought" if name == "base" else name
        print(f"    {count:>12,.1f}  {label}")
    print("  What to do in each situation (most common first):")
    rows = sorted(plan.visits.items(), key=lambda t: -t[1])[: 10]
    for s, n in rows:
        a = plan.policy[s]
        print(f"    {model.describe(s):90.90} -> {a.name}  (reached {n:,.1f}x)")
    start = model.start_state()
    alts = q_values(plan, start)[:4]
    print("  From a fresh base, the options compare as (expected cost to finish):")
    for name, v in alts:
        print(f"    {name:40} {_fmt(v + plan.base_price, divine)}")
    assumed = sorted(n for n in book.missing if n.startswith("Bench:"))
    if assumed:
        print(f"  Assumed {book.bench_default}c for bench crafts without a known cost: {', '.join(assumed)}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="poecraft", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("items", help="list the rare items in a build")
    p.add_argument("--build", required=True)
    p.set_defaults(fn=cmd_items)

    p = sub.add_parser("plan", help="cheapest way to get one item")
    p.add_argument("--build")
    p.add_argument("--item", type=int, help="item number from `poecraft items`")
    p.add_argument("--item-file", help="file with item text copied from PoB or the game")
    p.add_argument("--league", help="trade league, default: the snapshot's or the current challenge league")
    p.add_argument("--prices", help="price snapshot JSON (default: fetch from poe.ninja, cached 15 min)")
    p.add_argument("--base-price", type=float, help="override the starting base price, in chaos")
    p.add_argument("--buy-price", type=float, help="price of the finished item on trade, in chaos")
    p.add_argument("--slack", type=int, default=0, help="let every line accept this many tiers below the one written")
    p.add_argument("--allow-missing", type=int, default=0, help="accept a finished item missing this many of the lines")
    p.add_argument("--bench-default", type=float, default=5.0, help="chaos cost assumed for unknown bench crafts")
    p.add_argument("--cache", help="data cache folder (default ~/.cache/poecraft)")
    p.set_defaults(fn=cmd_plan)

    p = sub.add_parser("prices", help="save a poe.ninja price snapshot")
    p.add_argument("--league")
    p.add_argument("--out", default="prices.json")
    p.set_defaults(fn=cmd_prices)

    args = ap.parse_args(argv)
    if args.cmd == "plan" and not (args.build or args.item_file):
        ap.error("plan needs --build with --item, or --item-file")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
