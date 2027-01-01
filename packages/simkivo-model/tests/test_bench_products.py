"""LLM-bench products: cases are written self-contained and their outputs parse into KPIs."""

import os
import subprocess

import pytest
from pydantic import ValidationError
from simkivo_model.meshers import problem
from simkivo_model.products import bench_beam, bench_channel, bench_cylinder


def test_beam_case_and_kpis(tmp_path):
    p = bench_beam.BeamParams(length_m=0.2, width_m=0.02, thickness_m=0.01, youngs_modulus_pa=2.1e11,
                              tip_load_n=750, load_direction="thickness")
    info = bench_beam.write_case(tmp_path, p, bench_beam.BeamOptions())
    assert info["cells"] == 400 * 20
    d = (tmp_path / "0/D").read_text()
    assert "traction uniform (0 -3750000 0)" in d  # 750 N over 10 mm x 20 mm
    allrun = (tmp_path / "Allrun").read_text()
    assert "runApplication solidDisplacementFoam" in allrun and "CONVERGED" in allrun
    assert "runParallel solidDisplacementFoam" in allrun and "max_ranks=8\n" in allrun
    tip = "# Time areaAverage(D)\n500 (1e-9 -1e-3 0)\n60000 (1e-10 -5.7959e-03 0)\n"
    k = bench_beam.kpis(tip, p, "yes\n")
    assert k == {"tip_deflection_m": 5.7959e-3, "iterations": 60000, "reaction_force_n": 750.0,
                 "root_moment_nm": 150.0, "converged": "yes"}
    assert bench_beam.series(tip, p)["tip_deflection_m"] == [1e-3, 5.7959e-3]
    # the width direction bends about the stiff side
    assert bench_beam.geometry(p.model_copy(update={"load_direction": "width"})) == (0.02, 0.01)


@pytest.mark.parametrize(("flags", "np", "cells", "ranks"), [
    (None, "4", 20, 1),  # dev container: ranks share cores
    ("", "4", 20, 4), ("", "1", 20, 1),
    ("", "16", 20, 8), ("", "4", 4, 1),  # at least 1000 cells per rank
])
def test_beam_ranks(tmp_path, flags, np, cells, ranks):
    p = bench_beam.BeamParams(length_m=0.2, width_m=0.02, thickness_m=0.01, load_direction="thickness")
    bench_beam.write_case(tmp_path, p, bench_beam.BeamOptions(cells_through_depth=cells))
    env = {"PATH": os.environ["PATH"], "NP": np} | ({} if flags is None else {"SIMKIVO_MPIRUN_FLAGS": flags})
    stubs = """
set -eo pipefail
runApplication() { echo "serial $*"; }
runParallel() { echo "parallel $NP $*"; }
foamDictionary() { :; }
touch log.solidDisplacementFoam
. ./Allrun
"""
    out = subprocess.run(["bash", "-c", stubs], cwd=tmp_path, env=env, check=True,
                         capture_output=True, text=True).stdout.splitlines()
    solver = "solidDisplacementFoam"
    assert (f"parallel {ranks} {solver}" if ranks > 1 else f"serial {solver}") in out


def test_channel_case_and_kpis(tmp_path):
    p = bench_channel.ChannelParams(gap_m=0.001, length_m=0.1, depth_m=0.05, flow_rate_m3s=5e-6,
                                    kinematic_viscosity_m2s=1e-6, density_kgm3=1000,
                                    section_1_m=0.03, section_2_m=0.08)
    info = bench_channel.write_case(tmp_path, p, bench_channel.ChannelOptions())
    assert info["estimates"]["mean_velocity_ms"] == pytest.approx(0.1)
    assert "point (0.03 0 0)" in (tmp_path / "system/controlDict").read_text()
    files = {"section1": "# Time areaAverage(p)\n165 0.0840\n", "section2": "165 0.0240\n",
             "flow_inlet": "165 -5e-06\n", "flow_outlet": "165 5e-06\n"}
    k = bench_channel.kpis(files, p)
    assert k["pressure_drop_pa"] == pytest.approx(60.0)  # kinematic x density
    assert k["mass_imbalance_pct"] == 0
    with pytest.raises(ValidationError):
        bench_channel.ChannelParams(length_m=0.1, section_1_m=0.03, section_2_m=0.2)


@pytest.mark.skipif(problem("gmsh") is not None, reason="on request: uv sync --group gmsh")
def test_cylinder_mesh_and_kpis(tmp_path):
    p = bench_cylinder.CylinderParams(channel_length_m=2.2, channel_height_m=0.41, diameter_m=0.1,
                                      center_x_m=0.2, center_y_m=0.2, inlet_profile="parabolic",
                                      inlet_velocity_ms=0.3, kinematic_viscosity_m2s=1e-3,
                                      density_kgm3=1, ref_velocity_ms=0.2)
    info = bench_cylinder.write_case(tmp_path, p, bench_cylinder.CylinderOptions(cells_around_cylinder=48))
    assert info["cells"] > 1000
    assert info["estimates"]["reynolds_mean_diameter"] == pytest.approx(20)
    msh = (tmp_path / "mesh.msh").read_text()
    for name in ("inlet", "outlet", "walls", "cylinder", "frontAndBack", "fluid"):
        assert f'"{name}"' in msh
    u = (tmp_path / "0/U").read_text()
    assert "fixedProfile" in u and "(0.205 (0.3 0 0))" in u  # centre-line peak
    assert "magUInf 0.2;" in (tmp_path / "system/controlDict").read_text()
    coeff = "# Time Cd Cd(f) Cd(r) Cl Cl(f) Cl(r)\n613 5.5772 2.78 2.79 0.0111 0.004 0.006\n"
    force = "# Time total_x total_y total_z\n613 1.11544e-04 2.2e-07 0 0 0 0 0 0 0\n"
    probe = "# Time p p\n613 0.13217 0.01510\n"
    k = bench_cylinder.kpis(coeff, force, probe, p)
    assert k["Cd"] == 5.5772 and k["drag_per_depth_n_m"] == pytest.approx(0.0111544)
    assert k["dp_front_rear_pa"] == pytest.approx(0.11707)
    # the coefficients default to the inlet (peak) velocity: a trap for an unasked reference
    assert bench_cylinder.CylinderParams().u_ref == 0.1


def test_beam_section_case_kpis_and_depth_limit(tmp_path):
    from simkivo_model.products import bench_beam_section as bs

    p = bs.SectionParams(breadth_m=0.02, depth_m=0.01)
    info = bs.write_case(tmp_path, p, bs.SectionOptions())
    assert "traction uniform (0 -3750000 0)" in (tmp_path / "0/D").read_text()  # load across the depth
    assert info["estimates"]["mass_kg"] == pytest.approx(7850 * 0.02 * 0.01 * 0.2)
    assert bs.SectionParams.model_validate_json((tmp_path / "params.json").read_text()) == p
    k = bs.kpis("500 (1e-9 -1e-3 0)\n60000 (1e-10 -5.7959e-03 0)\n", p, "yes\n")
    assert k["tip_deflection_m"] == 5.7959e-3 and k["converged"] == "yes"
    assert k["max_bending_stress_mpa"] == pytest.approx(6 * 750 * 0.2 / (0.02 * 0.01**2) / 1e6)
    # the reference deflection: Euler-Bernoulli plus the shear part
    assert bs.reference_deflection(p) == pytest.approx(5.714e-3 * 1.0, rel=0.01)
    with pytest.raises(ValidationError, match="at most 4 x breadth"):
        bs.SectionParams(breadth_m=0.005, depth_m=0.021)


def test_truss_problems_reproduce_the_published_optima(tmp_path):
    """The job's optimiser on its own stiffness model (CalculiX runs on the cluster)."""
    import json

    from simkivo_model.products import bench_truss as bt
    from simkivo_model.products import truss_job as tj

    cases = [(bt.TrussParams(problem="ten_bar", displacement_limit_in=2.0), 5060.85),
             (bt.TrussParams(problem="ten_bar", displacement_limit_in=50.0), 1593.2),  # stress only
             (bt.TrussParams(problem="twenty_five_bar", displacement_limit_in=0.35), 545.16)]
    for p, published in cases:
        pr = bt.problem(p, bt.TrussOptions(starts=12))
        d = tj.optimize(pr)
        assert d["feasible"] and d["weight"] == pytest.approx(published, abs=0.02), p
        assert tj.margins(pr, __import__("numpy").array(d["areas"])).min() > -1e-5
    info = bt.write_case(tmp_path, cases[0][0], bt.TrussOptions())
    assert info == {"solver": "calculix", "command": "${SIMKIVO_SOLVERS:-/opt/solvers}/calculix/run_case.sh",
                    "members": 10, "design_variables": 10, "load_cases": 1}
    assert (tmp_path / "truss_job.py").exists() and "ccx -i truss" in (tmp_path / "Allrun").read_text()
    # results.json -> KPIs; an infeasible optimisation says so
    r = {"weight": 5060.85, "max_displacement": 2.0, "max_stress": 25.0, "max_stress_ratio": 1.0,
         "displacement_limit": 2.0, "solver_check_diff_pct": 0.0, "optimizer_feasible": "yes",
         "starts_at_best": 28, "areas": [30.5, 0.1]}
    k = bt.kpis(json.dumps(r))
    assert k["weight_lb"] == 5060.85 and k["area_1_in2"] == 30.5 and k["optimizer_feasible"] == "yes"
    assert bt.kpis('{"optimizer_feasible": "no"}') == {"optimizer_feasible": "no"}
    assert bt.kpis("") == {}


def test_truss_ccx_input_and_output_round_trip(tmp_path):
    import numpy as np
    from simkivo_model.products import bench_truss as bt
    from simkivo_model.products import truss_job as tj

    pr = bt.problem(bt.TrussParams(problem="twenty_five_bar"), bt.TrussOptions())
    a = np.full(8, 1.0)
    tj.write_ccx(pr, a, str(tmp_path / "truss.inp"))
    inp = (tmp_path / "truss.inp").read_text()
    assert inp.count("*STEP") == 2 and inp.count("TYPE=T3D2") == 1 and "*CLOAD, OP=NEW" in inp
    # a .dat as CalculiX writes it, from the exact displacements: the check reproduces them
    own = tj.solve(pr, a)
    lines = []
    for u, _ in own:
        lines += ["", " displacements (vx,vy,vz) for set NALL and time  0.1000000E+01", ""]
        lines += [f"{n + 1:10d} {u[3 * n]: .6E} {u[3 * n + 1]: .6E} {u[3 * n + 2]: .6E}" for n in range(10)]
    (tmp_path / "truss.dat").write_text("\n".join(lines) + "\n")
    design = {"feasible": True, "areas": a.tolist(), "starts_at_best": 1}
    r = tj.check(pr, design, str(tmp_path / "truss.dat"))
    assert r["solver_check_diff_pct"] < 1e-4 and r["weight"] == pytest.approx(tj.weight(pr, a))


def _naca0012_loop(n=120):
    """Closed NACA 0012 (sharp trailing edge), from the trailing edge over the upper side."""
    import numpy as np
    x = 0.5 * (1 + np.cos(np.linspace(0, np.pi, n)))
    t = 0.6 * (0.2969 * np.sqrt(x) - 0.1260 * x - 0.3516 * x**2 + 0.2843 * x**3 - 0.1036 * x**4)
    upper = np.c_[x, t]
    lower = np.c_[x[::-1], -t[::-1]][1:-1]
    return np.vstack([upper, lower])


def test_airfoil_c_mesh_levels_are_valid_and_round_trip(tmp_path):
    import numpy as np
    from simkivo_model.products import airfoil_mesh as am

    loop = _naca0012_loop()
    counts = []
    for level in (0, 1):
        m = am.build(loop, level=level, farfield=50.0)
        info = am.write_su2(m, tmp_path / f"L{level}.su2")
        nj, nc, _ = m["points"].shape
        assert info["inverted_cells"] == 0
        assert info["nodes"] == nj * nc - (m["wake"] + 1)  # the wake cut and the trailing edge share nodes
        assert info["first_spacing"] == pytest.approx(2e-6, rel=0.05)
        assert np.abs(m["points"][-1, :, 1]).max() == pytest.approx(50.0)
        counts.append(info["cells"])
        text = (tmp_path / f"L{level}.su2").read_text()
        assert f"MARKER_ELEMS= {m['surface']}" in text
        back = am.read_su2_wall(tmp_path / f"L{level}.su2")
        assert len(back) == m["surface"] and back[0, 0] == pytest.approx(1.0)
        assert back[1, 1] > back[-1, 1]  # upper surface first
    assert 1.8 < counts[1] / counts[0] < 2.2  # sqrt(2) finer in each direction


def test_airfoil_opt_kpis_and_config_keys():
    import json

    from simkivo_model.products import bench_airfoil_opt as ba

    r = {"feasible": "yes", "optimizer_evaluations": 60, "drag_ratio": 0.62, "moment_ok": "yes",
         "baseline_opt_mesh": {"CD": 0.0207}, "best_opt_mesh": {"CD": 0.0131},
         "baseline_verify": {"CD": 0.01974, "CMz": 0.104, "area": 0.07784, "aoa": 2.66},
         "optimum_verify": {"CD": 0.01224, "CMz": 0.0919, "area": 0.07790, "aoa": 2.70}}
    k = ba.kpis(json.dumps(r))
    assert k["drag_ratio"] == 0.62 and k["drag_counts"] == pytest.approx(122.4)
    assert k["moment_coefficient"] == pytest.approx(-0.0919)  # SU2's MOMENT_Z is -CM
    assert k["area_ratio"] == pytest.approx(0.07790 / 0.07784)
    assert k["opt_mesh_drag_ratio"] == pytest.approx(0.0131 / 0.0207)
    assert ba.kpis('{"feasible": "no", "optimizer_evaluations": 3}') == {"feasible": "no", "optimizer_evaluations": 3}
    assert ba.kpis("") == {}
    text = ba._set("MACH_NUMBER= 0.729\nITER= 5000", MACH_NUMBER=0.734, CONV_FIELD="DRAG")
    assert "MACH_NUMBER= 0.734" in text and "ITER= 5000" in text and text.endswith("CONV_FIELD= DRAG")


@pytest.fixture
def fake_tutorial(tmp_path, monkeypatch):
    """SU2's tutorial files without the network: a NACA 0012 mesh and a short config."""
    from simkivo_model.products import airfoil_mesh as am
    from simkivo_model.products import bench_airfoil_flow as bf
    from simkivo_model.products import bench_airfoil_opt as ba

    src = tmp_path / "tutorial"
    src.mkdir()
    am.write_su2(am.build(_naca0012_loop(), level=0, farfield=20.0), src / "mesh_RAE2822_turb.su2")
    (src / "turb_SA_RAE2822.cfg").write_text("% comment\nSOLVER= RANS\nMACH_NUMBER= 0.729\nCFL_NUMBER= 10.0\n"
                                             "OPT_BOUND_UPPER= 1E10\nOPT_BOUND_LOWER= -1E10\n")
    for mod in (ba, bf):
        monkeypatch.setattr(mod, "tutorial_file", lambda name: src / name)


def test_airfoil_flow_case_mesh_choices_and_kpis(tmp_path, fake_tutorial):
    import json

    from simkivo_model.products import bench_airfoil_flow as bf

    for mesh_type, wake in (("c", 0.002), ("c", 0.0), ("o", 0.002)):
        out = tmp_path / f"{mesh_type}-{wake}"
        info = bf.write_case(out, bf.AirfoilFlowParams(), bf.AirfoilFlowOptions(
            mesh_type=mesh_type, mesh_level=0, wake_spacing=wake, lift_mode="two_aoa", cfl=5.0))
        assert info["mesh"]["inverted_cells"] == 0 and (out / "mesh.png").stat().st_size > 10_000
        assert "CFL_NUMBER= 5.0" in (out / "base.cfg").read_text()
        job = json.loads((out / "airfoil.json").read_text())
        assert job["flow"]["lift_mode"] == "two_aoa" and not (out / "job.json").exists()
        assert "airfoil_job.py flow" in (out / "Allrun").read_text()
    r = {"CL": 0.824, "CD": 0.02075, "CMz": 0.1066, "rms_rho": -5.6, "aoa": 2.67, "iterations": 16000,
         "converged": "yes", "lift_mode": "fixed_aoa_then_lift"}
    k = bf.kpis(json.dumps(r))
    assert k["drag_counts"] == pytest.approx(207.5) and k["moment_coefficient"] == -0.1066
    assert bf.kpis('{"converged": "no", "error": "SU2 stopped"}') == {"converged": "no"}


def test_airfoil_opt_options_reach_the_optimiser_config(tmp_path, fake_tutorial):
    from simkivo_model.products import bench_airfoil_opt as ba

    out = tmp_path / "opt"
    ba.write_case(out, ba.AirfoilOptParams(), ba.AirfoilOptOptions(opt_level=0, constraint_weight=0.001,
                                                                    bump_bound=1e10, cfl=7.5))
    cfg = (out / "opt" / "opt.cfg").read_text()
    assert "* 0.001; ( AIRFOIL_AREA" in cfg and "OPT_BOUND_UPPER= 1e+10" in cfg and "CFL_NUMBER= 7.5" in cfg
    default = tmp_path / "default"
    ba.write_case(default, ba.AirfoilOptParams(), ba.AirfoilOptOptions(opt_level=0))
    cfg = (default / "opt" / "opt.cfg").read_text()
    assert "* 0.01; ( AIRFOIL_AREA" in cfg and "OPT_BOUND_UPPER= 0.01" in cfg and "OPT_BOUND_LOWER= -0.01" in cfg


def test_airfoil_flow_drag_spread_from_the_history(tmp_path, monkeypatch):
    import importlib
    import json
    import sys

    (tmp_path / "airfoil.json").write_text(json.dumps({"flow": {}}))
    src = __import__("simkivo_model.products.airfoil_mesh", fromlist=["x"]).__file__
    for f in ("airfoil_job.py", "airfoil_mesh.py"):
        (tmp_path / f).write_text((__import__("pathlib").Path(src).parent / f).read_text())
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop("airfoil_job", None)
    job = importlib.import_module("airfoil_job")
    rows = ['"Inner_Iter","CD","CL"'] + [f"{i},{0.02076 + (0.00006 if i % 2 else 0)},{0.824}" for i in range(2000)]
    (tmp_path / "history.csv").write_text("\n".join(rows) + "\n")
    assert job.drag_spread(tmp_path) == pytest.approx(0.6)
    sys.modules.pop("airfoil_job", None)
