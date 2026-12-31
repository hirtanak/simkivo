"""Values that are not finite numbers are never ranked, feasible or in a front."""

import math

import pytest
from simkivo_api.analysis import feasible, pareto, rank


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, None, True, "1"])
def test_not_a_finite_number(bad):
    items = [{"a": bad, "b": 0.0}, {"a": 1.0, "b": 1.0}]
    assert rank(items, "a", "lower") == rank(items, "a", "higher") == [1]
    assert pareto(items, {"a": "lower", "b": "lower"}) == [1]
    assert not feasible(items[0], [{"kpi": "a", "op": ">=", "value": 0.0}])
    assert not feasible(items[0], [{"kpi": "a", "op": "<=", "value": 0.0}])
