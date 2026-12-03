"""What "better" means: goals are weighted mixes of PoB output stats, plus floors."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Goal:
    key: str
    label: str
    weights: dict[str, float]
    # Largest relative drop allowed in these stats (e.g. -0.05 = may lose up to 5%).
    max_drop: dict[str, float] = field(default_factory=dict)


GOALS: dict[str, Goal] = {
    "dps": Goal("dps", "More damage", {"DPS": 1.0}, {"TotalEHP": -0.05, "Life": -0.05}),
    "tank": Goal("tank", "More tankiness", {"TotalEHP": 0.6, "SecondMinimalMaximumHitTaken": 0.4}, {"DPS": -0.05}),
    "balanced": Goal("balanced", "Balanced", {"DPS": 0.5, "TotalEHP": 0.5}, {"DPS": -0.05, "TotalEHP": -0.05}),
}

ELEMENTAL_RES = ("FireResist", "ColdResist", "LightningResist")
ATTRIBUTES = (("Str", "ReqStr"), ("Dex", "ReqDex"), ("Int", "ReqInt"))


def rel(new: dict, base: dict, key: str) -> float:
    b, n = base.get(key) or 0.0, new.get(key) or 0.0
    if b == 0:
        return 0.0 if n == 0 else 1.0
    return n / b - 1.0


def score(goal: Goal, new: dict, base: dict) -> float:
    return sum(w * rel(new, base, k) for k, w in goal.weights.items())


def problems(goal: Goal, new: dict, base: dict) -> list[str]:
    """Reasons a change breaks something the build relies on."""
    out = []
    for k, limit in goal.max_drop.items():
        if rel(new, base, k) < limit:
            out.append(f"{_STAT_LABEL.get(k, k)} drops {abs(rel(new, base, k)) * 100:.0f}%")
    for k in ELEMENTAL_RES:
        b, n = base.get(k), new.get(k)
        if b is not None and n is not None and n < min(b, 75) - 0.5:
            out.append(f"{k.replace('Resist', '')} res falls to {n:.0f}%")
    for have, need in ATTRIBUTES:
        if (new.get(need) or 0) > (new.get(have) or 0) and not (base.get(need) or 0) > (base.get(have) or 0):
            out.append(f"not enough {have} ({new.get(have, 0):.0f} of {new.get(need, 0):.0f})")
    return out


_STAT_LABEL = {"DPS": "Damage", "TotalEHP": "Effective HP", "Life": "Life",
               "SecondMinimalMaximumHitTaken": "Max hit"}
