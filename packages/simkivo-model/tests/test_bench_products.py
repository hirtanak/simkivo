"""LLM-bench products: cases are written self-contained and their outputs parse into KPIs."""

import os
import subprocess

import pytest
from pydantic import ValidationError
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
