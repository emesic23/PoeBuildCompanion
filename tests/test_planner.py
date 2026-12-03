"""Planner tests on a small made-up mod pool, so they run without downloading game data."""

import random

import pytest

from poecraft.craftmodel import CraftModel, PriceBook, RARE_MOD_COUNT
from poecraft.gamedata import Base, GameData, Mod
from poecraft.itemtext import parse_item_text
from poecraft.requirements import match_item
from poecraft.solver import solve


def mod(mid, affix, group, text, weight, level=1):
    return Mod(mid, affix, "", (text,), level, group, ("ring", "default"), (weight, 0), ())


MODS = [
    mod("Life1", "Prefix", "Life", "+(10-19) to maximum Life", 1000),
    mod("Life2", "Prefix", "Life", "+(20-29) to maximum Life", 500),
    mod("Mana1", "Prefix", "Mana", "+(10-19) to maximum Mana", 1000),
    mod("Armour1", "Prefix", "Armour", "+(10-19) to Armour", 1000),
    mod("Fire1", "Suffix", "Fire", "+(10-19)% to Fire Resistance", 1000),
    mod("Cold1", "Suffix", "Cold", "+(10-19)% to Cold Resistance", 1000),
    mod("Light1", "Suffix", "Light", "+(10-19)% to Lightning Resistance", 1000),
    mod("Dex1", "Suffix", "Dex", "+(10-19) to Dexterity", 1000),
]


@pytest.fixture
def data():
    base = Base("Test Ring", "Ring", None, frozenset({"ring", "default"}), {}, None)
    return GameData({m.id: m for m in MODS}, {"explicit": MODS, "jewel": [], "abyss": []}, {"Test Ring": base}, [])


ITEM = """Rarity: RARE
Test Item
Test Ring
Item Level: 84
Implicits: 0
+25 to maximum Life
+15% to Fire Resistance
"""


def test_match_tiers(data):
    m = match_item(parse_item_text(ITEM, data), data)
    assert [r.matched.id for r in m.requirements] == ["Life2", "Fire1"]
    assert m.requirements[0].acceptable == {"Life2"}


def _exact_reroll_hit_chance(pool, wanted, runs=200_000, seed=0):
    """Roll rares the way the game does (weighted, one mod per group, 3+3 slots)."""
    rng = random.Random(seed)
    hits = 0
    counts = list(RARE_MOD_COUNT.items())
    for _ in range(runs):
        r, acc, n = rng.random(), 0.0, 4
        for k, p in counts:
            acc += p
            if r <= acc:
                n = k
                break
        groups, pre, suf, got = set(), 0, 0, set()
        for k in range(n):
            # A rare always has a prefix and a suffix: the first two draws fill one of each.
            side = "Prefix" if k == 0 else "Suffix" if k == 1 else None
            cand = [(m, w) for m, w in pool if m.group not in groups and (side is None or m.affix == side)
                    and ((m.affix == "Prefix" and pre < 3) or (m.affix == "Suffix" and suf < 3))]
            x = rng.random() * sum(w for _, w in cand)
            for m, w in cand:
                x -= w
                if x <= 0:
                    break
            groups.add(m.group)
            pre += m.affix == "Prefix"
            suf += m.affix == "Suffix"
            got.add(m.id)
        hits += wanted <= got
    return hits / runs


def test_reroll_odds_match_simulation(data):
    m = match_item(parse_item_text(ITEM, data), data)
    model = CraftModel(data, m, PriceBook({"Chaos Orb": 1, "Orb of Alchemy": 0.2}))
    dist = model._reroll_rare(model.start_state())
    p_model = sum(p for s, p in dist.items() if model.is_goal(s))
    p_exact = _exact_reroll_hit_chance(m.pool, {"Life2", "Fire1"})
    assert abs(p_model - p_exact) / p_exact < 0.05


def test_chaos_only_cost_is_geometric(data):
    m = match_item(parse_item_text(ITEM, data), data)
    model = CraftModel(data, m, PriceBook({"Chaos Orb": 1.0, "Orb of Alchemy": 0.2}))
    plan = solve(model, base_price=3.0, start_label="white")
    p = sum(pr for s, pr in model._reroll_rare(model.start_state()).items() if model.is_goal(s))
    # Alchemy once, then Chaos until both mods hit: 3 + 0.2 + (1 - p) / p chaos.
    assert plan.expected_cost == pytest.approx(3.0 + 0.2 + (1 - p) / p, rel=1e-6)
    assert plan.usage["Chaos Orb"] == pytest.approx((1 - p) / p, rel=1e-6)


def test_exalt_slam_used_when_cheaper(data):
    m = match_item(parse_item_text(ITEM, data), data)
    cheap = {"Chaos Orb": 1.0, "Orb of Alchemy": 0.2, "Exalted Orb": 0.01, "Orb of Annulment": 0.01,
             "Orb of Scouring": 0.01, "Regal Orb": 0.01, "Orb of Transmutation": 0.01, "Orb of Alteration": 0.01,
             "Orb of Augmentation": 0.01}
    chaos_only = solve(CraftModel(data, m, PriceBook({"Chaos Orb": 1.0, "Orb of Alchemy": 0.2})), 3.0, "white")
    mixed = solve(CraftModel(data, m, PriceBook(cheap)), 3.0, "white")
    assert mixed.expected_cost < chaos_only.expected_cost


def test_every_action_is_a_full_distribution(data):
    """Each action's outcome probabilities sum to 1 in every reachable state (CraftModel asserts this)."""
    from poecraft.solver import _graph
    m = match_item(parse_item_text(ITEM, data), data)
    prices = {n: 1.0 for n in ("Chaos Orb", "Exalted Orb", "Orb of Annulment", "Orb of Scouring", "Orb of Alchemy",
                               "Orb of Transmutation", "Orb of Alteration", "Orb of Augmentation", "Regal Orb",
                               "Foulborn Exalted Orb", "Foulborn Regal Orb", "Foulborn Orb of Augmentation",
                               "Farric Wolf Alpha", "Farric Lynx Alpha", "Craicic Croaker", "Fracturing Orb")}
    states, acts = _graph(CraftModel(data, m, PriceBook(prices)), 10.0)
    names = {a.name for a in acts.values() for a in a}
    assert any(n.startswith("Beast:") for n in names) and "Fracturing Orb" in names
    for a_list in acts.values():
        for a in a_list:
            assert abs(sum(a.outcomes.values()) - 1.0) < 1e-9


def test_foulborn_cuts_low_tiers(data):
    m = match_item(parse_item_text(ITEM, data), data)
    model = CraftModel(data, m, PriceBook({}))
    W = model._foulborn()
    life = 0  # requirement 0 is the Life group: Life2 is acceptable, Life1 is the lower tier
    assert W.good[life] == model.w0.good[life] and W.bad[life] == 0


def test_rare_reforge_has_both_sides(data):
    m = match_item(parse_item_text(ITEM, data), data)
    model = CraftModel(data, m, PriceBook({}))
    for s, p in model._reroll_rare(model.start_state()).items():
        assert min(model.counts(s)) >= 1
    assert sum(model._reroll_rare(model.start_state()).values()) == pytest.approx(1.0)


def test_generation_weight_multiplies_spawn_weight():
    m = Mod("A", "Prefix", "", ("x",), 1, "g", ("wand", "default"), (1000, 0), ("attack",),
            gen_keys=("wand", "default"), gen_vals=(50, 100))
    assert m.weight_for(frozenset({"wand"})) == 500
    assert m.weight_for(frozenset({"default"})) == 0


def test_bench_only_line_without_crafted_marker():
    bench = Mod("Bench0", "Suffix", "of Craft", ("+(13-15)% to Fire and Chaos Resistances",), 81, "FireChaos", (), (), ())
    from poecraft.gamedata import BenchCraft
    base = Base("Test Ring", "Ring", None, frozenset({"ring", "default"}), {}, None)
    d = GameData({**{x.id: x for x in MODS}, bench.id: bench}, {"explicit": MODS, "jewel": [], "abyss": []},
                 {"Test Ring": base}, [], [BenchCraft(bench, frozenset({"Ring"}))])
    m = match_item(parse_item_text(ITEM + "+15% to Fire and Chaos Resistances\n", d), d)
    assert not m.unmatched and m.requirements[-1].bench_only
