import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from simkivo_api import scoring


def traj(peak=100.0, crush=30.0, energy=2500.0, n=399):
    t = np.linspace(0, 1, n)
    y = np.zeros((n, 4))
    y[:, 0] = crush * np.sin(np.pi / 2 * t)  # crush rises to its max at the end
    y[:, 2] = peak * np.exp(-((t - 0.1) / 0.05) ** 2)
    y[:, 3] = energy * t
    return y


def test_per_design_errors_on_the_forecast():
    truth = traj()
    r = scoring.per_design(truth, traj(peak=110, crush=27, energy=2525))
    assert r["peak_force_rel"] == pytest.approx(0.10)
    assert r["max_crush_rel"] == pytest.approx(0.10)
    assert r["final_energy_rel"] == pytest.approx(0.01)
    assert r["force_rmse_kN"] == pytest.approx(np.sqrt(np.mean((0.1 * truth[:, 2]) ** 2)))
    # separate models: KPIs from one, the force history from another
    tp, tc, te = scoring.kpis(truth)
    sep = scoring.per_design(truth, kpi=(1.1 * tp, 0.9 * tc, te), force=truth[:, 2])
    assert sep["peak_force_rel"] == pytest.approx(0.10) and sep["force_rmse_kN"] == 0
    assert "force_rmse_kN" not in scoring.per_design(truth, kpi=(1, 1, 1))


def test_groups_are_judged_by_mean_and_worst_and_need_three_designs():
    good = {"peak_force_rel": 0.02, "max_crush_rel": 0.03, "final_energy_rel": 0.001, "force_rmse_kN": 5}
    off = {**good, "max_crush_rel": 0.20}
    s = scoring.score([good, good, good, good, off], ["a", "a", "a", "b", "b"])
    assert s["a"]["verdict"] == "pass" and s["a"]["n"] == 3
    assert s["b"]["verdict"] == "insufficient"
    # mean crush 0.064 > 5 % and worst 0.20 > 15 %
    assert s["all"]["verdict"] == "fail" and s["all"]["max_crush_worst"] == pytest.approx(0.20)
    assert s["all"]["max_crush_rel"] == pytest.approx((4 * 0.03 + 0.20) / 5)
    worst_only = scoring.score([good] * 9 + [{**good, "max_crush_rel": 0.16}], ["a"] * 10)
    assert worst_only["all"]["max_crush_rel"] < 0.05 and worst_only["all"]["verdict"] == "fail"
    energy = scoring.score([{**good, "final_energy_rel": 0.02}] * 3, ["a"] * 3)
    assert energy["all"]["verdict"] == "fail"  # the consistency check


def test_objective_ranks_by_rmse_inside_the_gates_and_penalises_outside():
    n = scoring.NAMES
    inside = {n["force_rmse_kN"]: 12.0, n["peak_force_rel"]: 0.04, n["max_crush_rel"]: 0.05,
              scoring.WORST: 0.15, n["final_energy_rel"]: 0.005}
    assert scoring.objective(inside)[0] == 12.0
    out = {**inside, n["max_crush_rel"]: 0.06, scoring.WORST: 0.30}
    # the PoC's problem3/crash_metrics.py (memo 15.13): 10 x excess / gate per term
    expect = 12.0 * (1 + 10 * 0.01 / 0.05 + 10 * 0.15 / 0.15)
    assert scoring.objective(out)[0] == pytest.approx(expect)
    assert scoring.objective({n["force_rmse_kN"]: 1.0})[0] is None


def test_autosim_metric_functions_match_per_design():
    truth, pred = traj(), traj(peak=95, crush=33)
    assert scoring.peak_force_err(pred, truth, {}, None) == pytest.approx(0.05)
    assert scoring.max_crush_err(pred, truth, {}, None) == pytest.approx(0.10)
    assert scoring.force_rmse(pred, truth) == scoring.per_design(truth, pred)["force_rmse_kN"]


def test_configure_maps_other_field_orders():
    saved = dict(scoring.ROLES), dict(scoring.GATES)
    try:
        y = traj()[:, [3, 2, 1, 0]]  # energy, force, velocity, crush
        scoring.configure(crush=3, force=1, energy=0, gates={"peak": 0.1})
        assert scoring.kpis(y) == pytest.approx((100.0, 30.0, 2500.0), rel=1e-3)
        assert scoring.GATES["peak"] == 0.1
    finally:
        scoring.ROLES.update(saved[0])
        scoring.GATES.update(saved[1])


def test_scoring_runs_alone_without_simkivo(tmp_path):
    """The export copies the file into AutoSim's Python, where simkivo is not installed."""
    src = Path(scoring.__file__)
    text = src.read_text()
    assert "simkivo" not in "".join(line for line in text.splitlines()
                                    if line.startswith(("import", "from")))
    copy = tmp_path / "metrics.py"
    copy.write_text(text + "\nconfigure(crush=0, force=2, energy=3, gates={})\n")
    code = (f"import importlib.util as u, sys; s = u.spec_from_file_location('m', {str(copy)!r}); "
            "m = u.module_from_spec(s); s.loader.exec_module(m); "
            "print(m.GATES['crush'], any(k.startswith('simkivo') for k in sys.modules))")
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True,
                         cwd=tmp_path, check=False)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["0.05", "False"]
