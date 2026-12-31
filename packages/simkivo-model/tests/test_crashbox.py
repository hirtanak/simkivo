import itertools
import re

import numpy as np
import pytest
from simkivo_model import meshers
from simkivo_model.kpi import crash_arrays, crash_kpis, engine_status, force_coeffs
from simkivo_model.opencourant_deck import RWALL_TH_TITLE, write_deck
from simkivo_model.products.crashbox import Bead, CrashBoxParams, export, midsurface
from simkivo_model.shell_mesh import ShellMesh

MESHERS = [m for m in ("meshnavo", "gmsh") if meshers.problem(m) is None]
if "gmsh" in MESHERS:
    meshers.load_mesher("gmsh")  # before CadQuery (see simkivo_model.meshers)


def free_edges(m: ShellMesh) -> int:
    edges: dict[tuple[int, int], int] = {}
    for conn in (m.quads, m.trias):
        for el in conn:
            for a, b in zip(el, np.roll(el, -1)):
                k = (min(a, b), max(a, b))
                edges[k] = edges.get(k, 0) + 1
    return sum(1 for c in edges.values() if c == 1)


def test_midsurface_area_and_bead_validation():
    assert midsurface(CrashBoxParams()).Area() == pytest.approx(4 * 60 * 200)
    with pytest.raises(ValueError, match="overlap"):
        CrashBoxParams(beads=[Bead(z=50), Bead(z=55)])
    with pytest.raises(ValueError, match="too deep"):
        CrashBoxParams(beads=[Bead(z=50, depth=20)])


@pytest.mark.parametrize("mesher", MESHERS)
@pytest.mark.parametrize("params", [CrashBoxParams(), CrashBoxParams(beads=[Bead(z=60, faces="xy")])])
def test_mesh_is_conformal(tmp_path, params, mesher):
    export(params, str(tmp_path / "m.step"))
    m = meshers.mesh_step_shell(tmp_path / "m.step", 5.0, mesher)[0]
    perimeter_elems = round(2 * (params.width + params.depth) / 5.0)
    # only the two open ends are free edges -> faces are stitched together
    assert free_edges(m) == 2 * perimeter_elems
    assert m.nodes[:, 2].min() == pytest.approx(0) and m.nodes[:, 2].max() == pytest.approx(200)


def _check_columns(text: str) -> list[str]:
    """Every value must end exactly where its header label ends (fixed-width Radioss format)."""
    problems = []
    lines = text.splitlines()
    for i, (h, d) in enumerate(itertools.pairwise(lines)):
        if not h.startswith("#") or h.startswith("#RADIOSS") or d.startswith(("#", "/", "DEF")):
            continue
        label_ends = [m.end() for m in re.finditer(r"\S+", h[1:])]
        value_ends = [m.end() for m in re.finditer(r"\S+", d)]
        label_ends = [e + 1 for e in label_ends]
        if not set(value_ends) <= set(label_ends):
            problems.append(f"line {i + 2}: {d!r} vs header {h!r}")
    return problems


@pytest.mark.parametrize("mesher", MESHERS)
def test_deck_fixed_width_columns(tmp_path, mesher):
    export(CrashBoxParams(), str(tmp_path / "m.step"))
    m = meshers.mesh_step_shell(tmp_path / "m.step", 10.0, mesher)[0]
    starter, engine = write_deck(tmp_path, "cb", m, 1.6)
    text = starter.read_text()
    assert _check_columns(text) == []
    assert text.count("/RWALL/PLANE/") == 2
    assert f"/TH/RWALL/2\n{RWALL_TH_TITLE}" in text
    assert "/RUN/CB/1" in engine.read_text()


def test_crash_kpis_from_impulses():
    # impactor 10 kg at 10 m/s, constant 10 kN crush force for 10 ms -> v drops by 10 m/s
    t = np.linspace(0, 10, 1001)
    f = 10_000.0  # N
    impulse = f * t  # N*ms
    ie = 0.5 * 10 * (10**2 - (10 - f * t / 10_000) ** 2) * 1000  # mJ
    head = ['"time"', '"tube   IE"',
            *[f'"{RWALL_TH_TITLE}   1 base   var {i}"' for i in range(6)],
            *[f'"{RWALL_TH_TITLE}   2 impactor   var {i}"' for i in range(6)]]
    rows = [",".join(head)]
    for ti, Ii, ei in zip(t, impulse, ie):
        rows.append(",".join(map(str, [ti, ei, 0, 0, -Ii, 0, 0, 0, 0, 0, Ii, 0, 0, 0])))
    k = crash_kpis("\n".join(rows), mass_kg=10, velocity_ms=10, filter_ms=0.1)
    assert k["peak_force_kN"] == pytest.approx(10, rel=0.02)
    assert k["max_crush_mm"] == pytest.approx(50, rel=0.01)  # v0*t/2
    assert k["absorbed_energy_J"] == pytest.approx(500, rel=0.01)
    assert k["mean_force_kN"] == pytest.approx(10, rel=0.02)
    assert k["energy_absorption_ratio"] == pytest.approx(1, rel=0.01)
    assert k["residual_energy_ratio"] == pytest.approx(0, abs=1e-3)


def _th(t, force_n=10_000.0, gap=0.0, v0=10.0, mass_g=10_000.0, drop=(), bump=None) -> str:
    """T01 CSV of a tube that pushes back with a constant force once the gap is closed."""
    t = np.asarray(t, float)
    impulse = force_n * np.maximum(t - gap / v0, 0)
    v = v0 - impulse / mass_g
    lost = 0.5 * mass_g * (v0**2 - v**2)  # mJ
    cols = {"INTERNAL ENERGY": 0.9 * lost, "KINETIC ENERGY": 0.5 * mass_g * v**2, "ROTATION ENERGY": 0 * t,
            "EXTERNAL WORK": 0 * t, "CONTACT ENERGY": 0.1 * lost, "HOURGLASS ENERGY": 0 * t, "ADDED MASS": 0 * t,
            "tube IE": 0.9 * lost, "tube MASS": 0 * t + 500.0, "tube HE": 0.01 * lost}
    if bump:
        cols[bump[0]] = cols[bump[0]] + np.linspace(0, bump[1], len(t))
    cols = {k: x for k, x in cols.items() if k not in drop}
    walls = {f"{RWALL_TH_TITLE}  1 base  var {i}": 0 * t for i in range(6)}
    walls |= {f"{RWALL_TH_TITLE}  2 impactor  var {i}": 0 * t for i in range(6)}
    # both walls carry the same impulse with opposite signs, as in the solver's files
    walls[f"{RWALL_TH_TITLE}  1 base  var 2"], walls[f"{RWALL_TH_TITLE}  2 impactor  var 2"] = -impulse, impulse
    cols |= walls
    rows = [",".join(f'"{h}"' for h in ["time", *cols])]
    rows += [",".join(repr(float(x)) for x in r) for r in zip(t, *cols.values())]
    return "\n".join(rows)


def test_crush_stroke_counts_from_the_first_contact():
    t = np.linspace(0, 14, 1401)
    k = crash_kpis(_th(t, gap=5.0), 10, 10, gap_mm=5.0)
    assert k["max_crush_mm"] == pytest.approx(55, abs=0.02)  # the impactor's travel: gap + 50 mm
    assert k["crush_stroke_mm"] == pytest.approx(50, abs=0.02)
    assert k["contact_time_ms"] == pytest.approx(0.5, abs=0.011)
    # it stops at 10.5 ms and goes back after that: the largest crush is there, not at the end
    assert k["stop_time_ms"] == pytest.approx(10.5, abs=0.011) and k["end_time_ms"] == 14
    assert k["final_impactor_velocity_ms"] == pytest.approx(-3.5)
    # without the gap the contact is known to one sample (0.1 mm)
    assert crash_kpis(_th(t, gap=5.0), 10, 10)["crush_stroke_mm"] == pytest.approx(50, abs=0.12)
    assert crash_kpis(_th(t, gap=5.0), 10, 10)["crush_stroke_tol_mm"] == pytest.approx(0.1, abs=0.01)
    assert k["crush_stroke_tol_mm"] == 0
    # a gap that the impulses contradict does not count
    off = crash_kpis(_th(t, gap=5.0), 10, 10, gap_mm=1.0)
    assert off["crush_stroke_mm"] == pytest.approx(50, abs=0.12) and off["crush_stroke_tol_mm"] > 0
    # no gap: both are the same
    k = crash_kpis(_th(t), 10, 10, gap_mm=0.0)
    assert k["crush_stroke_mm"] == k["max_crush_mm"]


def test_runs_that_end_early():
    before = crash_kpis(_th(np.linspace(0, 0.4, 41), gap=5.0), 10, 10, gap_mm=5.0)
    assert before["crush_stroke_mm"] is None and before["contact_time_ms"] is None
    assert before["stop_time_ms"] is None and before["base_force_work_ratio"] is None
    moving = crash_kpis(_th(np.linspace(0, 5, 501), gap=5.0), 10, 10, gap_mm=5.0)
    assert moving["stop_time_ms"] is None and moving["final_impactor_velocity_ms"] > 0
    # still moving, slowly: not rounded to a stop
    slow = crash_kpis(_th(np.linspace(0, 9.9998, 1001)), 10, 10)
    assert 0 < slow["final_impactor_velocity_ms"] < 5e-4 and slow["crush_complete"] == 0
    # not even when the stored speed is rounded to 0
    slower = crash_kpis(_th(np.linspace(0, 10 - 4e-7, 1001)), 10, 10)
    assert slower["final_impactor_velocity_ms"] == 0 and slower["crush_complete"] == 0
    assert slower["stop_time_ms"] is None
    assert crash_kpis(_th(np.linspace(0, 12, 1201)), 10, 10)["crush_complete"] == 1


def test_stroke_does_not_depend_on_the_output_interval():
    # 10 kN on 10 kg at 10 m/s: 50 mm after 10 ms, between two samples
    coarse = crash_kpis(_th([0, 4, 8, 12]), 10, 10, gap_mm=0.0, th_dt_ms=4.0, end_time_ms=12.0)
    assert coarse["crush_stroke_mm"] == pytest.approx(50) and coarse["stop_time_ms"] == pytest.approx(10)
    assert coarse["max_crush_mm"] == 48 and coarse["crush_complete"] == 1  # the largest sample, as before


def _without(text: str, lo: float, hi: float) -> str:
    head, *rows = text.splitlines()
    return "\n".join([head, *(r for r in rows if not lo <= float(r.split(",")[0]) < hi)])


def test_incomplete_histories_are_not_complete():
    full = _th(np.linspace(0, 14, 1401), gap=5.0)
    args = {"gap_mm": 5.0, "th_dt_ms": 0.01, "end_time_ms": 14.0}
    k = crash_kpis(full, 10, 10, **args)
    assert (k["history_complete"], k["crush_complete"], k["history_dropped_rows"]) == (1, 1, 0) and "_warnings" not in k
    # the start is lost: the travel is not known, and no number stands in for it
    start = crash_kpis(_without(full, 0, 4), 10, 10, **args)
    assert start["history_complete"] == start["crush_complete"] == 0 and "after the contact" in start["_warnings"][0]
    assert start["max_crush_mm"] is start["crush_stroke_mm"] is start["mean_force_kN"] is start["contact_time_ms"] is None
    hole = crash_kpis(_without(full, 3, 5), 10, 10, **args)
    assert hole["crush_complete"] == 0 and hole["history_max_gap_ms"] == pytest.approx(2, abs=0.02)
    assert "no samples between" in hole["_warnings"][0]
    # the end is lost, after the impactor stopped
    tail = crash_kpis(_without(full, 12, 99), 10, 10, **args)
    assert tail["stop_time_ms"] and tail["crush_complete"] == 0 and "it ends at" in tail["_warnings"][0]
    # one or two rows lost, or the first ones while the impactor flies freely: nothing changes
    for lo, hi in ((5, 5.015), (0, 0.025)):
        few = crash_kpis(_without(full, lo, hi), 10, 10, **args)
        assert few["crush_complete"] == 1 and few["crush_stroke_mm"] == pytest.approx(k["crush_stroke_mm"], abs=0.01)
        assert few["max_crush_mm"] == pytest.approx(k["max_crush_mm"], abs=0.01)
    # a restart that writes rows again leaves a complete history; one that starts later does not
    rows = full.splitlines()
    again = crash_kpis("\n".join([*rows[:800], *rows[600:]]), 10, 10, **args)
    assert (again["crush_complete"], again["history_dropped_rows"]) == (1, 200)
    late = crash_kpis("\n".join([*rows[:800], *rows[900:]]), 10, 10, **args)
    assert late["crush_complete"] == 0


def test_history_with_uneven_repeated_and_broken_rows():
    rng = np.random.default_rng(1)
    t = np.concatenate([[0.0], np.sort(rng.uniform(0, 12, 1500)), [12.0]])
    good = _th(t, gap=1.0)
    k = crash_kpis(good, 10, 10, gap_mm=1.0)
    assert k["crush_stroke_mm"] == pytest.approx(50, abs=0.02)
    assert k["peak_force_raw_kN"] == pytest.approx(10, rel=1e-3)
    assert k["base_force_work_ratio"] == pytest.approx(1, abs=0.03)
    # a restart writes earlier rows again; a killed run leaves half a row; a value overflows
    rows = good.splitlines()
    broken = [*rows[:900], *rows[700:900], rows[900].replace(rows[900].split(",")[1], "nan"), *rows[901:], rows[-1][:20]]
    a = crash_arrays("\n".join(broken), 10, 10)
    assert len(a["time_ms"]) == len(t) - 1 and np.all(np.diff(a["time_ms"]) > 0)
    assert crash_kpis("\n".join(broken), 10, 10, gap_mm=1.0)["crush_stroke_mm"] == pytest.approx(50, abs=0.02)
    # too short for any KPI
    assert crash_kpis("\n".join(rows[:2]), 10, 10) == {} == crash_kpis("", 10, 10)


def test_filtered_and_raw_force():
    k = crash_kpis(_th(np.linspace(0, 12, 1201)), 10, 10)
    assert k["peak_force_kN"] == pytest.approx(10) and k["peak_force_raw_kN"] == pytest.approx(10)
    # the moving average has samples on one side only at the ends: it reads low there
    f = crash_arrays(_th(np.linspace(0, 12, 1201)), 10, 10)["force_kN"]
    assert f[0] == pytest.approx(5, abs=0.5) and f[-1] == pytest.approx(5, abs=0.5)
    assert f[20:-20] == pytest.approx(10)


def test_energy_checks():
    t = np.linspace(0, 12, 1201)
    k = crash_kpis(_th(t), 10, 10)
    assert k["energy_balance_error_pct"] == pytest.approx(0, abs=1e-6)
    assert k["contact_energy_ratio"] == pytest.approx(1 / 9, abs=1e-4)
    assert k["hourglass_energy_ratio"] == pytest.approx(5 / 432, abs=1e-4)  # largest over the internal energy at the end
    assert k["added_mass_pct"] == 0
    tiny = crash_kpis(_th(t, bump=("ADDED MASS", -1e-10)), 10, 10)
    assert str(tiny["added_mass_pct"]) == "0.0"
    # 500 J at the start: 25 J too much is +5 %, the sign stays
    assert crash_kpis(_th(t, bump=("INTERNAL ENERGY", 25_000)), 10, 10)["energy_balance_error_pct"] == pytest.approx(5)
    assert crash_kpis(_th(t, bump=("CONTACT ENERGY", -25_000)), 10, 10)["energy_balance_error_pct"] == pytest.approx(-5)
    assert crash_kpis(_th(t, bump=("ADDED MASS", 5)), 10, 10)["added_mass_pct"] == pytest.approx(1)  # of the tube
    # columns that are not there: those checks are missing, not 0
    k = crash_kpis(_th(t, drop=("CONTACT ENERGY", "ADDED MASS", "HOURGLASS ENERGY", "tube HE")), 10, 10)
    assert not {"energy_balance_error_pct", "contact_energy_ratio", "added_mass_pct", "hourglass_energy_ratio"} & set(k)
    assert k["max_crush_mm"] > 0


def test_engine_energy_error():
    out = """   CYCLE    TIME      TIME-STEP  ELEMENT          ERROR  I-ENERGY    K-ENERGY T
       0   0.000      0.4227E-03 SH_3N       2119   0.0%   0.000      0.2500E+07
     500  0.2103      0.4152E-03 SH_3N       2149  -1.4%  0.1403E+06  0.2359E+07
    1000  0.4146      0.4015E-03 NODE        2140   0.3%  0.3199E+06  0.2180E+07
     NORMAL TERMINATION
"""
    assert engine_status(out)["energy_error_pct"] == -1.4
    assert "energy_error_pct" not in engine_status("nothing here 50.0%")


def test_force_coeffs_average():
    lines = ["# Time Cd Cs Cl CmRoll CmPitch CmYaw"]
    lines += [f"{i} {0.3 + (0.01 if i % 2 else -0.01)} 0 0.05 0 0 0" for i in range(1, 101)]
    k = force_coeffs("\n".join(lines), average_last=50)
    assert k["iterations"] == 100 and k["Cd"] == pytest.approx(0.3) and k["Cl"] == pytest.approx(0.05)


def test_transient_coeffs_merge_restarts_and_strouhal():
    from simkivo_model.kpi import transient_coeffs, transient_series

    def table(t0, t1):
        t = np.arange(t0, t1, 0.001)
        rows = [f"{x:.4f} {0.4 + 0.02 * np.sin(2 * np.pi * 12 * x):.6f} 0 "
                f"{0.1 * np.sin(2 * np.pi * 12 * x):.6f}" for x in t]
        return "# Time Cd Cs Cl\n" + "\n".join(rows)

    # second file restarts at 1.5 s and overlaps the first
    k = transient_coeffs([table(0, 2.0), table(1.5, 4.0)], avg_start=1.0, lref=1.42, u_inf=20)
    assert k["Cd_mean"] == pytest.approx(0.4, abs=1e-3)
    assert k["dominant_cl_hz"] == pytest.approx(12, abs=0.6)
    assert k["strouhal"] == pytest.approx(12 * 1.42 / 20, abs=0.05)
    assert k["sim_time_s"] == pytest.approx(3.999, abs=1e-3)
    s = transient_series([table(0, 2.0), table(1.5, 4.0)], max_points=100)
    assert len(s["time_s"]) == 100 and s["time_s"] == sorted(s["time_s"])


def test_trajectory_scalars_per_face_and_groups():
    from simkivo_model.products.crashbox import design_group, trajectory_scalars

    plain = trajectory_scalars(CrashBoxParams())
    assert list(plain)[:5] == ["width_mm", "depth_mm", "length_mm", "thickness_mm", "n_beads"]
    assert len(plain) == 5 + 2 * (1 + 2 * 3) and plain["bead_x_n"] == plain["bead_y1_z_mm"] == 0
    assert design_group(CrashBoxParams()) == ("plain", "plain")
    p = CrashBoxParams(beads=[Bead(z=120, faces="x"), Bead(z=170, faces="y"), Bead(z=150, faces="xy", depth=3)])
    s = trajectory_scalars(p)
    # from the struck end (highest z) down; the xy bead counts on both faces
    assert (s["bead_x_n"], s["bead_x1_z_mm"], s["bead_x1_depth_mm"], s["bead_x2_z_mm"]) == (2, 150, 3, 120)
    assert (s["bead_y_n"], s["bead_y1_z_mm"], s["bead_y2_z_mm"], s["bead_y2_width_mm"]) == (2, 170, 150, 12)
    assert s["n_beads"] == 3
    assert design_group(p) == ("3+ beads", "3+ beads y+xy+x")
    assert design_group(CrashBoxParams(beads=[Bead(z=150, faces="x"), Bead(z=175, faces="y")])) == \
        ("2 beads", "2 beads y+x")
    with pytest.raises(ValueError, match="3 beads on the x faces"):
        trajectory_scalars(CrashBoxParams(beads=[Bead(z=z) for z in (50, 100, 150)]))
