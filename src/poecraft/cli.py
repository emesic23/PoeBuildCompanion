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
from pathlib import Path

from . import pob
from .gamedata import default_cache_dir, load_gamedata
from .itemtext import parse_item_text
from .planner import PlanReport, plan_item
from .prices import fetch_snapshot, load_snapshot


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


def cmd_plan(args) -> int:
    data = load_gamedata(Path(args.cache) if args.cache else None)
    item = parse_item_text(_item_text(args), data)
    snap = load_snapshot(Path(args.prices) if args.prices else None, args.league, Path(args.cache or default_cache_dir()))
    rep = plan_item(item, data, snap, league=args.league, slack=args.slack, allow_missing=args.allow_missing,
                    base_price=args.base_price, bench_default=args.bench_default)
    divine = rep.divine
    m = rep.match
    print(f"Target: {item.name} ({m.base.name}, item level {item.item_level or '?'}"
          f"{', ' + '/'.join(m.influences) if m.influences else ''})")
    print(f"Prices: {rep.prices_source}, {rep.league}, {rep.prices_as_of}")
    print("\nRequirements (this tier or better):")
    for r in rep.requirements():
        how = "bench craft" if r["bench"] else f"weight {r['weight']:,.0f} of {r['sideWeight']:,.0f}"
        print(f"  {r['side'][0]}  {r['line']:60.60}  ({how})")
    for line in m.unmatched:
        print(f"  ?  {line}  (no rollable mod found; ignored)")
    print("\nBuy it: " + (_fmt(args.buy_price, divine) + " (your price)" if args.buy_price is not None else "not priced yet"))
    print(f"  Trade search: {rep.trade_link}")
    for n in rep.notes:
        print(f"\n{n}")
    if rep.plan is None:
        print(f"\n{rep.error}")
        return 1 if "price" in (rep.error or "") else 0
    _print_plan(rep, divine)
    if args.buy_price is not None:
        verdict = "Buy it" if args.buy_price <= rep.plan.expected_cost else "Craft it"
        print(f"\nVerdict: {verdict} ({_fmt(args.buy_price, divine)} to buy vs about {_fmt(rep.plan.expected_cost, divine)} to craft).")
    return 0


def _print_plan(rep: PlanReport, divine: float | None) -> None:
    plan = rep.plan
    print(f"\nCheapest craft found: start from a {plan.start_label} ({_fmt(plan.base_price, divine)})")
    print(f"  Expected total cost: {_fmt(plan.expected_cost, divine)}")
    print("  Expected currency used:")
    for u in rep.usage():
        print(f"    {u['count']:>12,.1f}  {u['name']}")
    print("  What to do in each situation (most common first):")
    for st in rep.steps(10):
        print(f"    {st['state']:90.90} -> {st['action']}  (reached {st['times']:,.1f}x)")
    print("  From a fresh base, the options compare as (expected cost to finish):")
    for a in rep.alternatives(4):
        print(f"    {a['action']:40} {_fmt(a['chaos'], divine)}")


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
