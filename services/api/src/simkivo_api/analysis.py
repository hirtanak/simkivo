"""Ranking and Pareto fronts over run KPIs, honouring each KPI's direction.

`better` per KPI is "lower", "higher" or "none" (a diagnostic such as the cell count: shown, never
optimised). The dashboard's `lib/study.ts` implements the same definitions.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

Kpis = Mapping[str, Any]


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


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


def change_pct(value: Any, base: Any) -> float | None:
    return (value - base) / abs(base) * 100 if _num(value) and _num(base) and base else None


def verdict(pct: float | None, better: str) -> str | None:
    """"better" / "worse" against the baseline; "changed" for a diagnostic KPI."""
    if pct is None or abs(pct) < 0.05:
        return None
    if better not in ("lower", "higher"):
        return "changed"
    return "better" if (pct > 0) == (better == "higher") else "worse"
