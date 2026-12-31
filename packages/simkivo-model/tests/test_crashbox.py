import itertools
import re

import numpy as np
import pytest
from simkivo_model.kpi import crash_kpis, force_coeffs
from simkivo_model.mesh import ShellMesh, mesh_shell
from simkivo_model.opencourant_deck import RWALL_TH_TITLE, write_deck
from simkivo_model.products.crashbox import Bead, CrashBoxParams, export, midsurface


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


@pytest.mark.parametrize("params", [CrashBoxParams(), CrashBoxParams(beads=[Bead(z=60, faces="xy")])])
def test_mesh_is_conformal(tmp_path, params):
    export(params, str(tmp_path / "m.step"))
    m = mesh_shell(tmp_path / "m.step", 5.0)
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


def test_deck_fixed_width_columns(tmp_path):
    export(CrashBoxParams(), str(tmp_path / "m.step"))
    m = mesh_shell(tmp_path / "m.step", 10.0)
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
