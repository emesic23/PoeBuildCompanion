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

The rules behind every method, with sources and confidence, are in [docs/crafting-mechanics.md](docs/crafting-mechanics.md).

### Methods modeled so far

- Basic orbs: Transmutation, Alteration, Augmentation, Regal, Alchemy, Chaos, Exalted, Annulment, Scouring.
- Essences that roll a required mod group, and bench crafts for required mods.
- "Prefix/Suffix Modifiers cannot be changed" on the bench, then Scouring.
- Fossils with resonators (the best few fossil sets per item, weights from RePoE).
- Foulborn Exalted Orb, Regal Orb and Orb of Augmentation: only the top K of each mod's T tiers can roll, K = floor(100 (T-1) / 175) + 1 (PoE wiki).
- Harvest: "reforge including a X modifier" for every tag a required mod carries, "add a X modifier and remove another" on non-influenced items, and "reforge including an Influence modifier" on influenced items. Lifeforce costs from PoEDB (3.30).
- Beastcrafting: add a prefix and remove a random suffix (Farric Wolf Alpha), the reverse (Farric Lynx Alpha), and an imprint before a Regal so a miss can be undone (Craicic Croaker).
- Fracturing Orb on non-influenced rares with 4+ mods. Fracturing an unwanted mod counts as a ruined base.
- Shaper/Elder/Conqueror exalts: for a target with one influence, the planner also tries a plain base and adds the influence with the exalt.
- Bench "Cannot roll Attack/Caster Modifiers" (1 Divine), then an Exalt or Foulborn Exalt, then removing the craft.
- Eldritch Chaos/Exalted/Annulment on body armour, helmets, gloves and boots, on either side (you pick the dominant side with embers/ichors).
- Hinekora's Lock before an Exalt or Chaos: the orb is used only when the preview helps.
- The 3.30 "1/2 Prefix (Suffix) Modifiers cannot be changed" locks (1/2 Divine) when the side has that many mods.
- Buying a new base is always an option, so "reset and try again" loops come out of the solve.
- `--slack N` accepts each line N tiers lower; `--allow-missing N` accepts a finished item lacking N lines.

Not modeled, and why:

- Awakener's Orb: only for targets with two influences (it merges two influenced items).
- Veiled Chaos/Exalted Orb and unveiling: only matter when the target has a veiled mod; PoB's mod data used here has no veiled pool.
- Harvest "more/less likely to receive the same modifier types": GGG hasn't published the weight change.
- Memory Strands bases and Orb of Unravelling: poe.ninja doesn't price strand bases.
- Eldritch implicits themselves, Orb of Conflict and Orb of Dominance: they change implicits or elevated mods, which the planner doesn't target yet.
- Multimod ("Can have up to 3 Crafted Modifiers"): the state keeps one bench craft at a time.
- Kingsmarch recombinators: need a second input item and its price; the solver plans one item at a time.
- Bench "Reroll 3 Modifiers" / "Reroll a Modifier" (3.29): no source says what they reroll.
- Beast splitting, Eternal Orbs, synthesis, Harvest keep-prefix/suffix: removed from the game.

### Assumptions to check

- Rare reforge mod counts: 4/5/6 mods with 8/12, 3/12, 1/12 (items) and 3 or 4 mods 50/50 (jewels, a guess).
- Magic rolls: 1 or 2 mods, 50/50 (a guess).
- Harvest "including a X modifier" is modeled as: the first mod comes from the tag's mods, the rest roll with that tag x10 more common (Craft of Exile's assumption).
- Beast recipes roll mods at the beast's level; the model assumes a high-level beast. Filler rare beasts cost 1c each (a guess).
- Harvest "add and remove": adds first, then removes a random other mod (Maxroll); it needs a free slot for the add.
- Fracturing Orb is allowed on jewels (the wiki doesn't say otherwise).
- Eldritch Chaos Orb rolls 1, 2 or 3 mods on its side, equally likely (a guess).
- A plain base poe.ninja doesn't list is priced at 5c (cluster jewel bases too, for now).
- Each random mod is picked by weight across both sides; a rare reforge always gets at least one prefix and one suffix.
- Junk mods' `adds_tags` are ignored (matters for small cluster jewels' one-notable limit).
- Bench costs come from the PoE wiki for the crafts listed in `craftmodel.BENCH_COSTS`; others default to `--bench-default` (5c) and the output says so.

## Craft planner web page

```
pip install -e ".[web]"
poecraft-craft                     # then open http://127.0.0.1:8766/craft
poecraft-craft --prices prices.json --league Covens
```

Paste a PoB code or pobb.in link, pick a rare item (or paste item text), choose how strict to be, and get the plan. `/craft?build=<code or link>&item=<PoB item id>` opens straight on an item. The page is a FastAPI `APIRouter` (`poecraft.craftweb.create_router()`), so another app can mount it.

## Network notes

poe.ninja asks third-party tools to send a descriptive User-Agent and respect caching. The trade site search is not part of GGG's documented API and sits behind Cloudflare; `poecraft.trade.search` honours rate-limit headers, but automated requests may be challenged, so the CLI also prints a ready-made search link.

This product isn't affiliated with or endorsed by Grinding Gear Games in any way.
