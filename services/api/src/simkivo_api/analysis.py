"""Ranking and Pareto fronts over run KPIs, honouring each KPI's direction.

`better` per KPI is "lower", "higher" or "none" (a diagnostic such as the cell count: shown, never
optimised). A study's constraints ({kpi, op "<=" | ">=", value}) limit KPIs of the results (e.g.
stress <= 200 MPa); only runs that satisfy all of them are candidates for the best design or the
front. For a product whose results only compare designs (products.Screening) a value may be uncertain:
then it orders nothing, and a limit it is too near to is undecided (`reliable`, `decide`). The API, the
chat tools and the qualification of the meshers (scripts/qualify_meshnavo.py) decide by these functions;
the dashboard's `lib/study.ts` implements the same definitions.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

Kpis = Mapping[str, Any]


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def objective_value(kpis: Kpis, key: str, better: str) -> float:
    """The KPI as a quantity to minimise."""
    if better not in ("lower", "higher"):
        raise ValueError(f"{key} is not an objective (better={better!r})")
    return kpis[key] if better == "lower" else -kpis[key]


def rank(items: Sequence[Kpis], key: str, better: str) -> list[int]:
    """Indices of the items that have `key`, best first."""
    have = [i for i, k in enumerate(items) if _num(k.get(key))]
    return sorted(have, key=lambda i: objective_value(items[i], key, better))


def pareto(items: Sequence[Kpis], objectives: Mapping[str, str]) -> list[int]:
    """Indices of the non-dominated items (no other item is at least as good on every objective and
    strictly better on one), sorted by the first objective."""
    keys = list(objectives)
    have = [i for i, k in enumerate(items) if all(_num(k.get(o)) for o in keys)]
    vals = {i: tuple(objective_value(items[i], o, objectives[o]) for o in keys) for i in have}
    front = [i for i in have
             if not any(all(x <= y for x, y in zip(vals[j], vals[i], strict=True)) and vals[j] != vals[i]
                        for j in have if j != i)]
    return sorted(front, key=lambda i: vals[i][0])


OPS = ("<=", ">=")


def violations(kpis: Kpis, constraints: Sequence[Mapping[str, Any]]) -> list[dict] | None:
    """The constraints ({kpi, op, value}) a run breaks, each with its KPI value and the amount
    (`by`, in the KPI's unit); [] = feasible; None = unknown (a constrained KPI is missing)."""
    out = []
    for c in constraints:
        v = kpis.get(c["kpi"])
        if not _num(v):
            return None
        by = v - c["value"] if c["op"] == "<=" else c["value"] - v
        if by > 0:
            out.append({"kpi": c["kpi"], "op": c["op"], "value": c["value"], "actual": v, "by": by})
    return out


def feasible(kpis: Kpis, constraints: Sequence[Mapping[str, Any]]) -> bool:
    """Every constraint holds (a run with a missing constrained KPI is not feasible)."""
    return violations(kpis, constraints) == []


def reliable(screening: Any, kpis: Kpis, keys: Iterable[str]) -> bool:
    """Whether designs may be ordered, and models taught, by these KPIs of a run."""
    return screening is None or not set(keys) & set(screening.unsure(kpis))


def with_margin(screening: Any, constraints: Sequence[Mapping[str, Any]], side: int = 1) -> list[dict]:
    """The constraints moved by what another mesh can change: a run that keeps them meets the given
    ones for certain (side=1); one that breaks them with side=-1 breaks the given ones for certain."""
    spread = screening.spread if screening else {}
    return [{**c, "value": c["value"] - side * (1 if c["op"] == "<=" else -1) * spread.get(c["kpi"], 0.0) * abs(c["value"])}
            for c in constraints]


def decide(screening: Any, kpis: Kpis, constraints: Sequence[Mapping[str, Any]]) -> str:
    """"feasible", "infeasible" (also when a constrained KPI is missing) or "undecided": no limit is
    broken for certain, but a value is uncertain or too near its limit."""
    unsure = screening.unsure(kpis) if screening else {}
    if violations(kpis, constraints) is None or violations(
            kpis, with_margin(screening, [c for c in constraints if c["kpi"] not in unsure], side=-1)):
        return "infeasible"
    if any(c["kpi"] in unsure for c in constraints) or violations(kpis, with_margin(screening, constraints)):
        return "undecided"
    return "feasible"


def qualified(screening: Any, items: Sequence[Kpis], keys: Sequence[str],
              constraints: Sequence[Mapping[str, Any]] = ()) -> list[int]:
    """Indices of the items that may be ranked, or be in a front, by `keys` under the constraints."""
    return [i for i, k in enumerate(items) if reliable(screening, k, keys) and decide(screening, k, constraints) == "feasible"]


def cautions(screening: Any, kpis: Kpis, objectives: Sequence[str],
             constraints: Sequence[Mapping[str, Any]] = ()) -> list[str]:
    """What not to conclude from a run's KPIs (products.Screening; None: nothing is known): the values
    used that depend on the mesh, and those so near a limit that another mesh may be on its other side."""
    if screening is None:
        return []
    unsure = screening.unsure(kpis)
    out = [why for k, why in unsure.items() if k in {*objectives, *(c["kpi"] for c in constraints)}]
    for c in constraints:
        k, v, limit, spread = c["kpi"], kpis.get(c["kpi"]), c["value"], screening.spread.get(c["kpi"])
        if k not in unsure and spread and _num(v) and decide(screening, kpis, [c]) == "undecided":
            out.append(f"{k} {v:g} is within {spread:.0%} of the limit {limit:g}, which is what the mesh can "
                       f"change: whether it is {c['op']} {limit:g} is not decided")
    return list(dict.fromkeys(out))


def constraint_margin(kpis: Kpis, c: Mapping[str, Any]) -> float:
    """<= 0 where the constraint holds, scaled by the limit (for models of the constraint)."""
    v = kpis[c["kpi"]] - c["value"] if c["op"] == "<=" else c["value"] - kpis[c["kpi"]]
    return v / (abs(c["value"]) or 1.0)


def change_pct(value: Any, base: Any) -> float | None:
    return (value - base) / abs(base) * 100 if _num(value) and _num(base) and base else None


def verdict(pct: float | None, better: str) -> str | None:
    """"better" / "worse" against the baseline; "changed" for a diagnostic KPI."""
    if pct is None or abs(pct) < 0.05:
        return None
    if better not in ("lower", "higher"):
        return "changed"
    return "better" if (pct > 0) == (better == "higher") else "worse"
