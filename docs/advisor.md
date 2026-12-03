# Build advisor

Paste a Path of Building build, pick a goal (more damage, more tankiness, or balanced), and get
suggested changes ordered by cost: free passive moves first, then cheap gem swaps, then items to
buy up to big-ticket uniques. Every number is Path of Building's own calculation.

## Run it

```
pip install -e .
poecraft-advisor            # then open http://127.0.0.1:8765 (Craft planner tab at /craft)
poecraft-advisor --league Covens --port 8765
```

The first build load downloads Path of Building (a pinned release, about 650 MB zip, about 370 MB
kept on disk under `~/.cache/poecraft/pob-engine`). Prices come from poe.ninja and are cached for
an hour; `--prices-snapshot tests/fixtures/ninja_uniques_gems_covens_2026-12-03.json` uses a saved
snapshot instead.

## How it works

- `poecraft.pobcalc` runs PoB's calc engine in a child process through LuaJIT (`lupa`), with no
  PoB install or window. `engine.py` downloads the pinned release and rewrites the two LuaJIT
  syntax extensions PoB uses (`x += 1`, `a?.b`) into standard Lua. `lua/advisor.lua` is the
  headless bootstrap plus a JSON API: load a build, switch loadout, and score passive
  additions/refunds, support gem swaps, and unique items using PoB's own what-if calculator.
- `poecraft.advisor` turns those numbers into suggestions: a goal is a weighted mix of PoB stats
  (`goals.py`) with floors (capped elemental res, attribute requirements, at most a 5% drop in the
  stat you are not optimising). Results are cached per loadout, so switching goal is instant.
- `web.py` + `static/index.html` is the page.

Takes about 40 seconds on a 120-point minion build (passives 10 s, gems 6 s, about 1,150 priced
uniques 23 s).

## Known limits (first slice)

- Masteries, jewels, flasks, cluster jewels and rare item upgrades are not suggested yet.
- Uniques are scored with PoB's default roll and the conditions your config tab sets.
- Gem swaps try every compatible support in your weakest support's socket only.
- PoB's `lua-utf8` C module is replaced with plain string functions (only used for number formatting).

## Tests

`pytest` runs the fast tests. `POECRAFT_RUN_POB=1 pytest tests/test_pobcalc_integration.py` runs
the real engine on `tests/fixtures/coven_necromancer_build.txt`.
