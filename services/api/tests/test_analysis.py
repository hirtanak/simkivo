import pytest
from simkivo_api.analysis import (
    change_pct,
    constraint_margin,
    feasible,
    pareto,
    rank,
    verdict,
    violations,
)
from simkivo_api.products import PRODUCTS

RUNS = [
    {"energy": 10.0, "peak": 5.0},   # 0: dominated by 2
    {"energy": 12.0, "peak": 7.0},   # 1: front (most energy)
    {"energy": 11.0, "peak": 4.0},   # 2: front
    {"energy": 9.0, "peak": 3.0},    # 3: front (lowest peak)
    {"peak": 1.0},                   # 4: missing energy
]


def test_rank_honours_direction():
    assert rank(RUNS, "energy", "higher") == [1, 2, 0, 3]
    assert rank(RUNS, "peak", "lower") == [4, 3, 2, 0, 1]


def test_pareto_mixed_directions():
    # sorted by the first objective (energy, best = highest first)
    assert pareto(RUNS, {"energy": "higher", "peak": "lower"}) == [1, 2, 3]
    assert pareto(RUNS, {"peak": "lower", "energy": "higher"}) == [3, 2, 1]


def test_pareto_ties_are_not_dominated():
    items = [{"a": 1.0, "b": 1.0}, {"a": 1.0, "b": 1.0}]
    assert pareto(items, {"a": "lower", "b": "lower"}) == [0, 1]


def test_diagnostic_kpi_is_not_an_objective():
    with pytest.raises(ValueError):
        rank(RUNS, "energy", "none")


def test_verdict():
    assert verdict(change_pct(0.41, 0.42), "lower") == "better"
    assert verdict(change_pct(0.43, 0.42), "lower") == "worse"
    assert verdict(change_pct(2e6, 1e6), "none") == "changed"
    assert verdict(change_pct(1.0, 1.0), "higher") is None
    assert change_pct(1.0, 0) is None


@pytest.mark.parametrize("name", sorted(PRODUCTS))
def test_product_objectives_are_ranked_kpis(name):
    p = PRODUCTS[name]
    assert 1 <= len(p.objectives) <= 2
    assert all(b in ("lower", "higher", "none") for b in p.better.values())
    assert all(p.better.get(k) in ("lower", "higher") for k in p.objectives)


def test_constraints_on_result_kpis():
    cons = [{"kpi": "peak", "op": "<=", "value": 5.0}, {"kpi": "energy", "op": ">=", "value": 10.0}]
    assert violations(RUNS[0], cons) == []  # limits are inclusive
    assert feasible(RUNS[0], cons) and not feasible(RUNS[1], cons)
    assert violations(RUNS[1], cons) == [{"kpi": "peak", "op": "<=", "value": 5.0, "actual": 7.0, "by": 2.0}]
    assert violations(RUNS[3], cons)[0]["kpi"] == "energy" and violations(RUNS[3], cons)[0]["by"] == 1.0
    assert violations(RUNS[4], cons) is None and not feasible(RUNS[4], cons)  # energy missing
    assert feasible(RUNS[4], [])
    # margins: <= 0 where the constraint holds, scaled by the limit
    assert constraint_margin(RUNS[1], cons[0]) == pytest.approx(0.4)
    assert constraint_margin(RUNS[2], cons[1]) == pytest.approx(-0.1)
