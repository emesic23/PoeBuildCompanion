"""Ranking logic, with a fake PoB so these run without the engine."""
from poecraft.advisor.engine import Advisor
from poecraft.advisor.goals import GOALS, problems, score
from poecraft.advisor.prices import Prices

BASE = {"DPS": 100.0, "TotalEHP": 1000.0, "Life": 5000.0, "SecondMinimalMaximumHitTaken": 8000.0,
        "FireResist": 75, "ColdResist": 75, "LightningResist": 75, "Str": 100, "ReqStr": 90}


def stats(**over):
    return {**BASE, **over}


class FakePob:
    def __init__(self):
        self.calls = []

    def info(self):
        return {"stats": BASE, "activeLoadout": "Late", "className": "Witch"}

    def set_loadout(self, name):
        return self.info()

    def passives(self, max_dist=3):
        self.calls.append("passives")
        return {"base": BASE, "candidates": [
            {"kind": "add", "id": 1, "name": "Minion Damage", "nodeType": "Normal", "points": 1,
             "stats": stats(DPS=103.0), "via": [], "nodeIds": [1]},
            {"kind": "add", "id": 2, "name": "Tiny", "nodeType": "Normal", "points": 1,
             "stats": stats(DPS=100.1), "via": [], "nodeIds": [2]},
            {"kind": "add", "id": 3, "name": "Glass", "nodeType": "Notable", "points": 1,
             "stats": stats(DPS=110.0, FireResist=60), "via": [], "nodeIds": [3]},
            {"kind": "refund", "id": 10, "name": "Dead Point", "nodeType": "Normal", "points": 1,
             "stats": stats(), "via": [], "nodeIds": [10]},
            {"kind": "refund", "id": 11, "name": "Useful", "nodeType": "Normal", "points": 1,
             "stats": stats(DPS=90.0), "via": [], "nodeIds": [11]},
        ]}

    def tree_combos(self, combos):
        return {"base": BASE, "results": [stats(DPS=103.0) for _ in combos]}

    def gems(self):
        return {"base": BASE, "groups": [{"index": 1, "activeSkill": "Raise Spectre", "current": [
            {"slot": 2, "name": "Minion Damage", "level": 20, "quality": 20, "without": stats(DPS=70.0)}],
            "swaps": [{"slot": 2, "replaces": "Minion Damage", "name": "Better Support", "level": 20,
                       "stats": stats(DPS=105.0)}]}]}

    def uniques(self, names):
        return {"base": BASE, "candidates": [
            {"name": "Pricey", "slot": "Belt", "replaces": "Rare belt", "stats": stats(DPS=150.0)},
            {"name": "Cheap", "slot": "Gloves", "replaces": "Rare gloves", "stats": stats(DPS=102.0)},
            {"name": "Worse", "slot": "Boots", "replaces": "Rare boots", "stats": stats(DPS=95.0)},
        ]}


PRICES = Prices(league="Test", fetched_utc="2026-12-03T00:00:00Z", divine_chaos=100.0, regret_chaos=2.0,
                uniques={"Pricey": 5000.0, "Cheap": 5.0, "Worse": 1.0}, gems={"Better Support": 1.0})


def test_suggestions_are_ordered_by_cost_then_gain():
    rep = Advisor(FakePob(), PRICES).advise("dps")
    costs = [s.cost_chaos for s in rep.suggestions]
    assert costs == sorted(costs)
    titles = [s.title for s in rep.suggestions]
    assert titles[0] == "Allocate Minion Damage"
    assert titles[-1] == "Buy Pricey for Belt"


def test_small_and_harmful_changes_are_left_out():
    titles = [s.title for s in Advisor(FakePob(), PRICES).advise("dps").suggestions]
    assert "Allocate Tiny" not in titles          # under 0.5%
    assert "Allocate Glass" not in titles         # uncaps fire res
    assert not any("Worse" in t for t in titles)  # loses damage
    assert "Refund Dead Point" in titles
    assert "Refund Useful" not in titles


def test_swaps_and_gems_are_priced():
    sugs = {s.title: s for s in Advisor(FakePob(), PRICES).advise("dps").suggestions}
    swap = sugs["Move 1 point: Dead Point to Minion Damage"]
    assert swap.cost_chaos == 2.0 and swap.points == 0
    assert sugs["Minion Damage to Better Support in Raise Spectre"].cost_chaos == 1.0


def test_changing_goal_reuses_pob_results():
    pob = FakePob()
    adv = Advisor(pob, PRICES)
    adv.advise("dps")
    adv.advise("tank")
    assert pob.calls.count("passives") == 1


def test_goal_floors():
    assert problems(GOALS["dps"], stats(TotalEHP=900.0), BASE) == ["Effective HP drops 10%"]
    assert problems(GOALS["dps"], stats(ReqStr=120), BASE) == ["not enough Str (100 of 120)"]
    assert abs(score(GOALS["balanced"], stats(DPS=110.0), BASE) - 0.05) < 1e-9
