# PoE Build Companion

Finds the cheapest way to get an item from your Path of Building build: buy it, or craft it from a base, at current market prices. Path of Exile 1 first; the game data sits behind one loader so PoE 2 can follow.

## Quick start

```bash
pip install -e .[dev]
poecraft items --build https://pobb.in/<id>            # list the build's rare items
poecraft plan  --build https://pobb.in/<id> --item 1   # plan one of them
poecraft plan  --item-file item.txt --buy-price 900    # item text copied from PoB or the game (Ctrl+C)
poecraft prices --league Covens --out prices.json      # save a poe.ninja price snapshot
```

`plan` prints the requirements it read from the item, a trade-site search link for buying it, and the cheapest crafting policy found: which starting base to buy, expected total cost, the currency it expects you to use, and what to do in each situation you will meet.

## How it works

| Step | Module | Source |
| --- | --- | --- |
| Read the build | `poecraft.pob` | PoB share code (zlib + URL-safe base64 XML), pobb.in, pastebin or a saved `.xml` |
| Parse an item | `poecraft.itemtext` | PoB item text or in-game Ctrl+C text |
| Mods, tiers, spawn weights, bases, essences, bench crafts | `poecraft.gamedata` | Path of Building's generated `src/Data/*.lua`, downloaded once and cached in `~/.cache/poecraft` |
| Match lines to mod tiers | `poecraft.requirements` | "this mod group, this tier or better" |
| Prices | `poecraft.prices` | poe.ninja economy API (currency exchange, essences, base types), cached 15 minutes |
| Buy-out search | `poecraft.trade` | Official trade site search; the query uses each mod's trade stat id from PoB data |
| Crafting model | `poecraft.craftmodel` | Compressed item states and what each action does to them |
| Cheapest policy | `poecraft.solver` | Policy iteration on a stochastic shortest-path problem, solved with sparse linear algebra |

The item state keeps only what matters for the goal: rarity, each requirement's status (missing, hit, low tier, bench-crafted, fractured) and how many prefix and suffix slots hold other mods. Roll odds come from spawn weights. Other mods are tracked by count, so the weight they remove from the pool is approximated by an average; a test checks the resulting odds against a full simulation of the game's rolling.

### Methods modeled so far

Orb of Transmutation, Alteration, Augmentation, Regal, Alchemy, Chaos, Exalted, Annulment, Scouring, every essence that rolls a required mod group, bench crafts for required mods, and the "Prefix/Suffix Modifiers cannot be changed" metacraft followed by Scouring. Buying a new base is always an option, so "reset and try again" loops come out of the solve.

Not modeled yet: fossils and resonators, Harvest, Eldritch currency, influence exalts and Awakener's Orb, Veiled Chaos, recombinators, beastcrafting, fractured starting bases, and "accept a lower tier" for each line. For top-tier items these are usually how the cheap routes work, so today's crafting costs for such items are an upper bound.

### Assumptions to check

- Rare reforge mod counts: 4/5/6 mods with 8/12, 3/12, 1/12 (items) and 3 or 4 mods 50/50 (jewels, a guess).
- Magic rolls: 1 or 2 mods, 50/50 (a guess).
- Bench costs come from the PoE wiki for the crafts listed in `craftmodel.BENCH_COSTS`; others default to `--bench-default` (5c) and the output says so.

## Network notes

poe.ninja asks third-party tools to send a descriptive User-Agent and respect caching. The trade site search is not part of GGG's documented API and sits behind Cloudflare; `poecraft.trade.search` honours rate-limit headers, but automated requests may be challenged, so the CLI also prints a ready-made search link.

This product isn't affiliated with or endorsed by Grinding Gear Games in any way.
