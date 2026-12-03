"""Find the cheapest crafting policy with policy iteration.

The craft is a stochastic shortest-path problem: from every item state pick
the action with the lowest (cost now + expected cost to finish). Policy
iteration solves each candidate policy exactly with a sparse linear system,
which stays fast even when the best plan is "spam Chaos 5,000 times".
"""

from __future__ import annotations

import random
from collections import Counter, deque
from dataclasses import dataclass, field

import numpy as np
from scipy.sparse import csr_matrix, identity
from scipy.sparse.linalg import splu, spsolve

from .craftmodel import Action, CraftModel, State

RESTART = "Buy a new base"


@dataclass
class Plan:
    start_label: str
    base_price: float
    expected_cost: float  # including the starting base
    policy: dict[State, Action]
    values: dict[State, float]
    model: CraftModel
    usage: dict[str, float] = field(default_factory=dict)  # expected count of each currency, plus "base"
    visits: dict[State, float] = field(default_factory=dict)  # expected times each state is reached
    sim: "SimResult | None" = None
    notes: list[str] = field(default_factory=list)


@dataclass
class SimResult:
    runs: int
    mean: float
    p50: float
    p90: float
    currency: dict[str, float]  # mean count used per craft
    bases: float  # mean bases bought
    visits: Counter


class Infeasible(Exception):
    pass


def _graph(model: CraftModel, base_price: float) -> tuple[list[State], dict[State, list[Action]]]:
    start = model.start_state()
    restart = Action(RESTART, base_price, {start: 1.0}, {"base": 1})
    seen = {start}
    order = [start]
    acts: dict[State, list[Action]] = {}
    q = deque([start])
    while q:
        s = q.popleft()
        if model.is_goal(s):
            acts[s] = []
            continue
        a = list(model.actions(s))
        if s != start:
            a.append(restart)
        acts[s] = a
        for act in a:
            for ns in act.outcomes:
                if ns not in seen:
                    seen.add(ns)
                    order.append(ns)
                    q.append(ns)
    return order, acts


def _initial_policy(model: CraftModel, states: list[State], acts: dict[State, list[Action]]) -> dict[State, Action]:
    """A policy that always finishes: work backwards from the goal states, giving each state an action
    with some chance of reaching a state already known to finish. Cheapest such action first."""
    done = {s for s in states if not acts[s]}  # goal states
    pol: dict[State, Action] = {}
    todo = [s for s in states if acts[s]]
    while todo:
        rest = []
        for s in todo:
            ok = [a for a in acts[s] if any(ns in done and ns != s for ns in a.outcomes)]
            if ok:
                pol[s] = min(ok, key=lambda a: a.cost)
            else:
                rest.append(s)
        if len(rest) == len(todo):
            break  # these states can't finish; leave them out so evaluation reports it
        done.update(s for s in todo if s in pol)
        todo = rest
    for s in todo:
        pol[s] = acts[s][0]
    return pol


def _system(states: list[State], idx: dict[State, int], pol: dict[State, Action], model: CraftModel):
    """Sparse (I - P) and cost vector for a policy. Goal states have no row entries, so V(goal) = 0."""
    n = len(states)
    rows, cols, vals = [], [], []
    c = np.zeros(n)
    for s, a in pol.items():
        i = idx[s]
        c[i] = a.cost
        for ns, p in a.outcomes.items():
            rows.append(i)
            cols.append(idx[ns])
            vals.append(p)
    P = csr_matrix((vals, (rows, cols)), shape=(n, n))
    A = identity(n, format="csr") - P
    return A.tocsc(), c


def _evaluate(states: list[State], idx: dict[State, int], pol: dict[State, Action], model: CraftModel) -> np.ndarray:
    A, c = _system(states, idx, pol, model)
    return np.asarray(spsolve(A, c))


def _usage(states, idx, pol, model) -> dict[str, float]:
    """Expected number of each currency used from the start state, solved exactly."""
    A, _ = _system(states, idx, pol, model)
    lu = splu(A)
    names = sorted({k for a in pol.values() for k in a.currency})
    start = idx[model.start_state()]
    out = {}
    for name in names:
        b = np.zeros(len(states))
        for s, a in pol.items():
            b[idx[s]] = a.currency.get(name, 0.0)
        out[name] = float(lu.solve(b)[start])
    return out


def solve(model: CraftModel, base_price: float, start_label: str, max_iter: int = 60) -> Plan:
    states, acts = _graph(model, base_price)
    idx = {s: i for i, s in enumerate(states)}
    # Each action as (cost, next-state indices, probabilities) for fast Q-values.
    compiled: dict[State, list[tuple[Action, float, np.ndarray, np.ndarray]]] = {}
    for s, al in acts.items():
        compiled[s] = [
            (a, a.cost, np.fromiter((idx[ns] for ns in a.outcomes), int), np.fromiter(a.outcomes.values(), float))
            for a in al
        ]
    pol = _initial_policy(model, states, acts)
    v = _evaluate(states, idx, pol, model)
    if not np.all(np.isfinite(v)) or (v < -1e-6).any():
        raise Infeasible("no finite-cost way to finish this item with the methods modeled")
    for _ in range(max_iter):
        changed = False
        for s, opts in compiled.items():
            if s not in pol:
                continue
            cur = pol[s]
            qs = [(cost + float(pr @ v[ix]), a) for a, cost, ix, pr in opts]
            cur_q = next(q for q, a in qs if a is cur)
            best_q, best = min(qs, key=lambda t: t[0])
            if best is not cur and best_q < cur_q - 1e-9 * max(1.0, abs(cur_q)):
                pol[s] = best
                changed = True
        if not changed:
            break
        v = _evaluate(states, idx, pol, model)
    values = {s: float(v[idx[s]]) for s in states}
    start = model.start_state()
    usage = _usage(states, idx, pol, model)
    usage["base"] = usage.get("base", 0.0) + 1.0
    A, _ = _system(states, idx, pol, model)
    e = np.zeros(len(states))
    e[idx[start]] = 1.0
    x = spsolve(A.T.tocsc(), e)
    visits = {s: float(x[idx[s]]) for s in states if s in pol and x[idx[s]] > 1e-9}
    return Plan(start_label, base_price, base_price + values[start], pol, values, model, usage, visits)


def q_values(plan: Plan, s: State) -> list[tuple[str, float]]:
    """Expected total remaining cost of each action from a state (for explaining a choice)."""
    out = []
    for a in plan.model.actions(s):
        out.append((a.name, a.cost + sum(p * plan.values.get(ns, 0.0) for ns, p in a.outcomes.items())))
    return sorted(out, key=lambda t: t[1])


def expected_steps(plan: Plan) -> float:
    return sum(n for k, n in plan.usage.items())


def simulate(plan: Plan, runs: int = 2000, seed: int = 1, step_budget: int = 3_000_000) -> "SimResult | None":
    """Monte Carlo runs of the plan for bad-luck percentiles. Skipped when a run is too long to simulate."""
    per_run = max(1.0, expected_steps(plan))
    runs = min(runs, int(step_budget / per_run))
    if runs < 200:
        return None
    max_steps = int(per_run * 50)
    rng = random.Random(seed)
    model = plan.model
    totals = []
    currency: Counter = Counter()
    visits: Counter = Counter()
    bases = 0
    cum = {}
    for s, a in plan.policy.items():
        outs = list(a.outcomes.items())
        acc, xs = 0.0, []
        for ns, p in outs:
            acc += p
            xs.append((acc, ns))
        cum[s] = xs
    for _ in range(runs):
        s = model.start_state()
        total = plan.base_price
        bases += 1
        steps = 0
        while not model.is_goal(s) and steps < max_steps:
            a = plan.policy[s]
            visits[(s, a.name)] += 1
            total += a.cost
            for name, n in a.currency.items():
                if name == "base":
                    bases += n
                else:
                    currency[name] += n
            r = rng.random()
            xs = cum[s]
            s = next((ns for acc, ns in xs if r <= acc), xs[-1][1])
            steps += 1
        totals.append(total)
    totals.sort()
    return SimResult(
        runs,
        sum(totals) / runs,
        totals[runs // 2],
        totals[int(runs * 0.9)],
        {k: c / runs for k, c in currency.items()},
        bases / runs,
        visits,
    )
