"""Runs computed under the same conditions: the only ones whose KPIs may be compared or learnt from.

A study holds designs (params), but each of its runs also has options. Where a product says which
of them change the results of one and the same design (`Product.condition`: load, mesh, ...), runs
that differ there are never mixed in a ranking, a front or a model's training data. Products
without it, e.g. those whose options are what a study varies, are not split.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from .db import Run
from .products import PRODUCTS


def flatten(d: Any, prefix: str = "") -> dict[str, Any]:
    """{"load": {"mass_kg": 50}} -> {"load.mass_kg": 50}"""
    if isinstance(d, dict):
        out: dict[str, Any] = {}
        for k, v in d.items():
            out |= flatten(v, f"{prefix}{k}.")
        return out
    return {prefix.rstrip("."): d}


def condition_key(product: str, options: dict | None) -> str:
    """Equal for options under which results can be compared."""
    cond = PRODUCTS[product].condition
    return json.dumps(cond(options or {}), sort_keys=True) if cond else ""


def split(runs: Iterable[Run]) -> list[list[Run]]:
    """The runs by condition, the most frequent first (on a tie the one computed last)."""
    groups: dict[str, list[Run]] = {}
    for r in runs:
        groups.setdefault(condition_key(r.product, r.options), []).append(r)
    return sorted(groups.values(), key=lambda g: (len(g), max(r.created_at for r in g)), reverse=True)


def main_group(runs: Iterable[Run]) -> list[Run]:
    """The runs of the most frequent condition."""
    return next(iter(split(runs)), [])


def labels(product: str, options: list[dict]) -> list[str]:
    """One text per set of options: the condition entries that differ between them ("" = none)."""
    cond = PRODUCTS[product].condition
    if not cond:
        return ["" for _ in options]
    full = [flatten(PRODUCTS[product].options.model_validate(o or {}).model_dump()) for o in options]
    keys = {k for o in options for k in flatten(cond(o or {}))}
    differ = [k for k in full[0] if k in keys and len({json.dumps(f[k]) for f in full}) > 1] if full else []
    return [", ".join(f"{k}={f[k]:g}" if isinstance(f[k], float) else f"{k}={f[k]}" for k in differ) for f in full]


def describe(runs: Iterable[Run]) -> list[dict]:
    """[{label, run_ids}] of the runs' conditions, the most frequent first; [] when they share one."""
    groups = split(runs)
    if len(groups) < 2:
        return []
    names = labels(groups[0][0].product, [g[0].options for g in groups])
    return [{"label": n, "run_ids": [r.id for r in g]} for n, g in zip(names, groups, strict=True)]
