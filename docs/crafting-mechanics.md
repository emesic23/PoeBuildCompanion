# PoE 1 crafting mechanics: what is known, where it comes from, and what the planner does

Patch: 3.29 (Covens) and the 3.30 notes. Checked 2026-12-03.

This is the reference the planner is built against. For each system it gives the rule, the numbers, how sure we are, the source, and how `poecraft` models it today. Confidence levels:

- **Data**: read straight from game data (PoB's generated Lua files, which come from the GGPK, or RePoE).
- **Official**: GGG patch notes or in-game text.
- **Measured**: a community test with published raw data.
- **Wiki**: stated on poewiki.net or PoEDB without a test we could see.
- **Guess**: no source gives a number; the planner picks one and says so.

Planner status: ✅ modeled, 〰️ modeled with a guess, ❌ not modeled.

## Sources worth knowing

| Source | What it gives | Notes |
|---|---|---|
| Path of Building `src/Data` (ModExplicit, ModJewel, ModJewelAbyss, ModJewelCluster, ModMaster, Essence, ClusterJewels, ModVeiled) | Every mod's text, tier, level, group, spawn weights, generation weights, tags; bench crafts; essences; cluster jewel skills | What the planner reads. Generated from game files each patch. |
| RePoE / repoe-fork (repoe-fork.github.io) | Same data as JSON, plus `adds_tags`, multiple groups per mod, fossils, crafting bench options | Planner reads its fossil table. The better long-term source for `adds_tags`. |
| Craft of Exile (craftofexile.com) | Calculators for most methods; its FAQ lists its own assumptions | Best independent oracle. Its Harvest x10 and Foulborn models are assumptions or out of date. |
| poewiki.net | Rules for every currency, Memory Strands tier formula, rare mod counts | Several pages cite private Discord tests. |
| how.poe.sale (`rules/claims.json`) | 118 sourced claims a planner relies on, each tagged by source kind | Many are the owner's rulings, not tests; we use the cited ones. |
| Rasslabsya4el/crafting-system (GitHub) | Design notes with sources for every method, including fits to raw test sheets | Recombinator exponent fit, Unravelling odds, Foulborn check against the wiki. |
| bekto/poe1-crafting-reverse | Hand-written JSON for Harvest, Eldritch, Recombinator | Says itself it isn't re-verified. |
| Denny Britz's 2024 PoE crafting MDP write-up | Same Bellman approach as ours | Warns that dropping junk-mod tags/groups from the state breaks the Markov assumption. |
| Raw test sheets: "Memory Strand Testing" (1,902 rows), "3.25 Recomb Diary" (u/Butsicles), Unravelling data (9,373 orbs) | Measured odds | Linked from the wiki and the Rasslabsya notes. |

## How a random mod is picked (applies to every orb)

- A mod can roll when the item has a free slot on its side, its group isn't on the item yet, and its level is at most the item level. **Data**. ✅
- Spawn weight = the first `weightKey` the item has. Then the first `weightMultiplierKey` the item has multiplies it as a percent ("generation weights"). For example, attack mods roll at 50% weight on wands, sceptres and staves. **Data** (RePoE docs). ✅ (added this round)
- Each pick is by weight across both sides together. how.poe.sale instead picks a side 50/50 first. No test settles it; we keep weight-proportional, which is what Craft of Exile does. **Guess**. 〰️
- A rolled mod's `adds_tags` change later weights (e.g. small cluster jewels can hold only one notable). PoB's export drops `adds_tags`; the planner ignores them. **Data**. ❌
- Junk mods (anything not in the target) are tracked as a count per side, with the average junk group's weight. Approximation of ours, exact in expectation only.

## Item shape

| Rule | Numbers | Source | Planner |
|---|---|---|---|
| Magic: 1 prefix + 1 suffix max | | Wiki, Craft of Exile | ✅ |
| Rare: 1 to 3 prefixes and 1 to 3 suffixes | Always at least one of each | Wiki (Modifier page) | ✅ (added this round) |
| Rare reforge mod count | 4/5/6 mods at 8:3:1 | Wiki; one 4,000-Chaos experiment (Gloorf); no GGG source | ✅ |
| Jewel: 2 prefixes + 2 suffixes; reforge gives 3 or 4 | Split unknown | Wiki | 〰️ 50/50 |
| Transmute/Alteration: 1 or 2 mods | Split unknown | Craft of Exile | 〰️ 50/50 |

## Basic currency

| Orb | Rule | Planner |
|---|---|---|
| Transmutation, Alteration, Augmentation, Regal, Alchemy, Chaos, Exalted, Scouring | Game text | ✅ |
| Annulment | Removes a random mod, uniform. Respects Prefix/Suffix "cannot be changed". Since 3.30 ignores Cannot roll Attack/Caster. **Official** | ✅ |
| Exalted | Can't add a group that's already present | ✅ |
| Vaal Orb | Four outcomes, equally likely: nothing; corrupted implicit; socket change; reroll to a random rare. **Wiki/Maxroll** | ❌ (not useful for building a target) |
| Orb of Dominance | Upgrades one influenced mod and removes another. Pick is uniform among pairs (how.poe.sale ruling) | ❌ |
| Catalysts | Quality only. Since 3.25 the amount depends on item level, not rarity | ❌ (don't change mods) |

## Essences

Reforge as Chaos, with the essence's mod placed first. They ignore every metamod (how.poe.sale). An essence with level cap N rolls only mods of level N or below. The planner uses the essence's mod per item class from PoB. ✅

## Fossils and resonators

Fossil weights come from RePoE. Multiple fossils multiply their factors. Nobody has a primary source for the composition, but every tool multiplies. **Data + Guess** 〰️. The planner tries the best few sets (1 to 4 fossils) per item. ✅

## Harvest (Horticrafting)

Costs are from PoEDB's Horticrafting table (3.30).

- **Reforge "including a X modifier. X modifiers are more common"**: at least one mod with the tag.
  - The planner draws the first mod from the tag, then the rest at x10 for the tag.
  - x10 is Craft of Exile's stated assumption; the game gives no number. **Guess**. 〰️ (x10 added this round)
  - how.poe.sale reads it as "reroll until one tagged mod is present". It gives similar odds when the tag is common.
- **Add a X mod, remove another**: adds first, then removes a random different mod (Maxroll). Respects metamods. ✅ (order fixed this round)
- **Reforge with an influence mod** (influenced rares). ✅
- **Damage-type conversions and quality enchants**: change one mod type into another. ❌
- **Removed**: keep prefixes/suffixes reforges and Synthesise (3.29 notes).

## Beastcrafting (3.29/3.30)

- Since 3.30, recipes need only the named red beast (no yellow beasts).
- Farric Wolf Alpha: add a prefix, remove a random suffix. Farric Lynx Alpha: the reverse. Both respect metamods: a locked side loses nothing, but the other side still gains. **Maxroll**. ✅
- Craicic Croaker (renamed from Chimeral): imprint of a magic item, then Regal. ✅
- Beast influence slams: an exalt that doesn't guarantee an influenced mod. ❌
- 3.29 replaced item splitting with Talisman fracture crafts. ❌ (Talisman only)

## Crafting bench and metacrafts

- Bench mods from PoB's ModMaster. Costs from the wiki for a few crafts; the rest default to 5c and the output says so. 〰️
- Prefix/Suffix "cannot be changed" (2 Divine) protects that side from Scouring, Annulment, Chaos and Harvest. ✅
- 3.30 adds "1/2 Prefix (Suffix) Modifier(s) cannot be changed" (1/2 Divine). GGG's FAQ says the protected mod is random and not shown. The planner uses them only when the side holds exactly that many mods, so the protected mod is known. ✅
- Cannot roll Attack/Caster Modifiers (1 Divine): blocks those tags for added mods, then you remove the craft. ✅
- Multimod (Can have up to 3 crafted mods): ❌ (the state keeps one bench craft).
- 3.29 "Reroll 3 Modifiers" (3 Chaos) and "Reroll a Modifier" (8 Chaos): no source says whether they reroll values or replace mods. ❌

## Foulborn currency and Memory Strands

- A Foulborn Augmentation, Regal or Exalted adds 75 to the Modifier Tier Rating. On an item with no strands, only the top K of each mod's T tiers can roll: K = floor(100 (T-1) / 175) + 1. That gives the wiki's list 1,1,2,2,3,3,4,5,5,6,6,7,7 for T = 1..13. **Wiki** (private Discord test, confirmed by the Rasslabsya check). ✅ (formula fixed this round; before it used 30 strands, which cut too many tiers)
- Memory Strands on an item: K = floor(100 (T-1) / (2.5 s + 147.5)) + 1. Checked on 1,902 rows of the strand test sheet with 0 violations. **Measured**. ❌ (poe.ninja doesn't price strand bases)
- Unsettled: whether a cut tier's weight moves to the kept tiers. We keep the kept tiers' own weights (the mod becomes rarer overall). 〰️
- Orb of Unravelling: each eligible mod rises with chance min(1, s × W_up / (2 × W_side)). Fitted on 9,373 orbs. **Measured**. ❌

## Eldritch currency

- An ember or ichor sets the Exarch or Eater implicit at a fixed tier. The higher tier is dominant: Exarch acts on prefixes, Eater on suffixes. With equal tiers, the orbs can't be used. Not on influenced items. **Official/Wiki**.
- Eldritch Chaos rerolls the dominant side, Eldritch Exalted adds to it, Eldritch Annulment removes from it. 〰️
  - How many mods Eldritch Chaos rolls on its side is unpublished; we use 1/2/3, equally likely. **Guess**.
  - The planner assumes you set dominance yourself and doesn't price the embers.
- Orb of Conflict: ❌

## Veiled mods

- Veiled Chaos: a Chaos reroll where one added mod becomes veiled, on its own side.
- Veiled Exalted: removes a random mod, then adds a veil (50/50 side if both have room). Not on an item that already has a veil.
- Unveiling: shows 3 options drawn by veiled weight without replacement. Crafting a mod of the same group first blocks it.

All of these are **Wiki/Maxroll**, and the pool is in PoB's ModVeiled. ❌ Only needed when the target has an unveiled-only mod. The planner now treats such lines as bench crafts when the bench offers them.

## Fracturing

- Fracturing Orb: rare with at least 4 mods, not influenced. Fractures one uniformly random mod; crafted mods count. **how.poe.sale/Wiki**. ✅
- 3.29 Fractured Fossil: fractures a random mod; not on fractured or influenced items. ❌ (needs a fossil-combo exception)

## Influence

- Shaper/Elder/Conqueror exalts add the influence plus one influenced mod. ✅ (single-influence targets)
- Awakener's Orb merges two single-influence items. It keeps one influenced mod from each (uniform among pairs) and rerolls the rest Chaos-style. Two open points: what happens when both kept mods share a group, and whether kept mods count in the 4/5/6 total. ❌ (two-influence targets)

## Kingsmarch recombinator (still in the game)

- Each input becomes the base with chance 1/2. Item level = min(floor((A+B)/2 + 2), max(A, B)).
- Prefixes of both inputs pool together, and so do suffixes.
- Kept count by pool size (3.25 guide, 217 to 424 combines per row):

  | Pooled | Kept 0 | Kept 1 | Kept 2 | Kept 3 |
  |---|---|---|---|---|
  | 1 | 41% | 59% | | |
  | 2 | | 67% | 33% | |
  | 3 | | 39% | 52% | 10% |
  | 4 | | 11% | 59% | 31% |
  | 5 | | | 43% | 57% |
  | 6 | | | 28% | 72% |

- Which mods survive: drawn by weight^α. α ≈ 0.92, with a 95% interval of 0.36 to 1.56 (fit on 40 + 28 observations). **Measured**.
- At most one exclusive mod survives. Since 3.26, exclusive mods on one side count once.
- ❌ It needs a second input item and its price, which the solver doesn't handle yet.

## Hinekora's Lock

You can preview any number of currencies before using one. The planner models one case: preview an Exalt or Chaos and use it only if it helps. how.poe.sale leaves it out entirely because the open-ended preview doesn't reduce to one method. 〰️

## Cluster jewels (added this round)

- The base comes with its enchantments: the passive count, jewel sockets, and what the small passives grant. These are bought with the base, not crafted.
- The "grant:" skill adds a tag (e.g. `affliction_minion_damage`) that decides which notables and "also grant" mods can roll. Data from PoB's ClusterJewels and ModJewelCluster. ✅
- A small cluster can hold only one notable; this is an `adds_tags` rule (`has_affliction_notable`) that the planner ignores. 〰️
- Base prices: poe.ninja's ClusterJewel overview is not in the price snapshot yet, so a guess is used. 〰️

## Removed or out of scope

- Eternal Orb, synthesis, Harvest keep-prefix/suffix reforges, beast item splitting, and incubators: removed from the game.
- Allflame bench: league mechanic, not modeled.
- Rog (Expedition): rerolls offers by weight; odds unpublished. ❌
- Gwennen: gambling; ❌

## Changes made this round, in short

1. Rares from any reforge always get at least one prefix and one suffix.
2. Generation weights are applied (attack mods at 50% on wands and other caster weapons).
3. The Foulborn tier cut uses the right formula; before, it cut too many tiers and made Foulborn look too good.
4. Harvest tag reforges make the tag x10 more common after the guaranteed mod.
5. Harvest add/remove adds first, then removes a different mod.
6. Lines that only the bench can make, like "+15% to Fire and Chaos Resistances", are matched to the bench craft even without PoB's {crafted} marker.
7. Cluster jewels are supported.
8. A plain base that poe.ninja doesn't list gets a 5c guess instead of stopping the plan.
