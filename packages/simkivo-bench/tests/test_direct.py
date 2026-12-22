"""Front metrics and references of the large suite's direct solutions."""

import numpy as np
import pytest
from simkivo_bench import direct


def test_hypervolume_and_igd_of_two_objective_fronts():
    ref = np.array([4.0, 4.0])
    front = np.array([[1.0, 3.0], [2.0, 2.0], [3.0, 1.0]])
    assert direct.hypervolume_2d(front, ref) == pytest.approx(3 * 1 + 2 * 1 + 1 * 1)
    # a dominated point adds nothing; points beyond the reference are ignored
    assert direct.hypervolume_2d(np.vstack([front, [[2.5, 2.5], [5.0, 0.5]]]), ref) == pytest.approx(6.0)
    assert direct.hypervolume_2d(np.zeros((0, 2)), ref) == 0.0
    assert direct.igd(front, front, np.ones(2)) == 0.0
    assert direct.igd(front, front[:1], np.ones(2)) == pytest.approx((0 + np.sqrt(2) + np.sqrt(8)) / 3)
    assert sorted(direct.nondominated(np.vstack([front, [[2.5, 2.5]]]))) == [0, 1, 2]


def test_beam_reference_front_is_monotone_and_meets_the_limits():
    ref = direct.beam_reference(n=80)
    assert len(ref) > 20
    assert np.all(np.diff(ref[:, 0]) > 0) and np.all(np.diff(ref[:, 1]) < 0)  # a trade-off
    # the lightest feasible design: the deepest section the stress limit allows at minimum mass
    assert ref[0, 0] == pytest.approx(7850 * 0.2 * min(
        b * h for b in np.linspace(0.005, 0.03, 80) for h in np.linspace(0.01, 0.02, 80)
        if h <= 4 * b and 6 * 750 * 0.2 / (b * h * h) / 1e6 <= 200), rel=1e-9)
