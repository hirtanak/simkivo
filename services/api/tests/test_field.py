"""Surface fields for field surrogates: extraction from foamToVTK patches and the backfill CLI."""


from pathlib import Path

import numpy as np
import pytest
import vtk
from simkivo_api.products import PRODUCTS, SCREEN_GROUPS, ScreenOptions
from simkivo_api.results import field_averaged, surface_field
from simkivo_api.runner import write_field
from vtk.util.numpy_support import numpy_to_vtk


def _patch(path, quads: list[list[tuple]], p: list[float], p_mean: list[float] | None = None):
    """A .vtp patch of quads with a cell array p (and pMean, as fieldAverage writes it)."""
    pts, cells = vtk.vtkPoints(), vtk.vtkCellArray()
    for q in quads:
        ids = [pts.InsertNextPoint(*c) for c in q]
        cells.InsertNextCell(4, ids)
    poly = vtk.vtkPolyData()
    poly.SetPoints(pts)
    poly.SetPolys(cells)
    arr = numpy_to_vtk(np.array(p, dtype=np.float64), deep=True)
    arr.SetName("p")
    poly.GetCellData().AddArray(arr)
    if p_mean is not None:
        mean = numpy_to_vtk(np.array(p_mean, dtype=np.float64), deep=True)
        mean.SetName("pMean")
        poly.GetCellData().AddArray(mean)
    w = vtk.vtkXMLPolyDataWriter()
    w.SetFileName(str(path))
    w.SetInputData(poly)
    w.Write()


def _vtk_case(root, mean: bool = False):
    """foamToVTK output; with `mean` the patches also carry pMean = 0.9 p (fieldAverage)."""
    def m(p):
        return [0.9 * v for v in p] if mean else None
    # two write times: only the last one counts
    for t, scale in ((0, 0.0), (500, 1.0)):
        b = root / "VTK" / f"case_{t}" / "boundary"
        b.mkdir(parents=True)
        # a 2 x 1 m plate facing -x (the flow), 1 x 1 m screen, the ground, an unknown patch
        for name, quad, p in (
                ("motorBike_frame%48", [(0, 0, 0), (0, 0, 1), (0, 2, 1), (0, 2, 0)], [200.0 * scale]),
                ("motorBike_screen", [(1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1)], [-50.0 * scale]),
                ("motorBike_rider-helmet%65", [(2, 0, 0), (2, 0, 1), (2, 1, 1), (2, 1, 0)], [10.0]),
                ("lowerWall", [(0, 0, 0), (4, 0, 0), (4, 0, 4), (0, 0, 4)], [0.0]),
                ("inlet", [(5, 0, 0), (5, 1, 0), (5, 1, 1), (5, 0, 1)], [1.0])):
            _patch(b / f"{name}.vtp", [quad], p, m(p))
    return root


def test_surface_field_of_the_last_write_time(tmp_path):
    a = surface_field(_vtk_case(tmp_path) / "VTK", 20.0, SCREEN_GROUPS)
    assert list(a["groups"]) == ["ground", "screen", "helmet", "rider", "bike"]
    names = [str(n) for n in a["patches"]]
    assert "inlet" not in names and len(a["cp"]) == 4  # unmatched patches are left out
    by = {n: i for i, n in enumerate(names)}
    frame = a["patch"] == by["motorBike_frame"]
    assert a["group"][frame][0] == 4 and a["group"][a["patch"] == by["motorBike_screen"]][0] == 1
    assert a["group"][a["patch"] == by["motorBike_rider-helmet"]][0] == 2
    assert a["cp"][frame][0] == pytest.approx(200 / (0.5 * 20**2))  # last time, not t = 0
    assert a["area"][frame][0] == pytest.approx(2.0)
    assert np.allclose(np.abs(a["normal"][frame][0]), [1, 0, 0])
    assert np.allclose(a["center"][frame][0], [0, 1, 0.5])
    assert a["center"].dtype == np.float32 and float(a["velocity"]) == 20.0
    assert not a["time_averaged"] and int(a["average_iterations"]) == 0
    assert surface_field(tmp_path / "missing", 20.0, SCREEN_GROUPS) == {}


def test_surface_field_prefers_the_time_averaged_pressure(tmp_path):
    a = surface_field(_vtk_case(tmp_path, mean=True) / "VTK", 20.0, SCREEN_GROUPS, 200)
    frame = a["patch"] == [str(n) for n in a["patches"]].index("motorBike_frame")
    assert a["cp"][frame][0] == pytest.approx(0.9 * 200 / (0.5 * 20**2))  # pMean, not p
    assert a["time_averaged"] and int(a["average_iterations"]) == 200
    # without pMean (runs before 0.6.1, or averaging off) the setting does not make it averaged
    b = surface_field(_vtk_case(tmp_path / "old") / "VTK", 20.0, SCREEN_GROUPS, 200)
    assert not b["time_averaged"] and int(b["average_iterations"]) == 0


def test_screen_options_average_the_last_iterations():
    assert ScreenOptions().average_iterations == 200
    assert ScreenOptions(iterations=300).average_iterations == 150  # the default fits short runs
    assert ScreenOptions(iterations=300, average_iterations=0).average_iterations == 0
    with pytest.raises(ValueError, match="must be below"):
        ScreenOptions(iterations=300, average_iterations=300)
    argv = PRODUCTS["motorbike_screen"].build_args(Path("/x"), {}, {"iterations": 1000})
    assert argv[argv.index("--average-iterations") + 1] == "200"


def test_field_saved_for_the_screen_product_and_backfilled(tmp_path, monkeypatch):
    res = _vtk_case(tmp_path / "runs" / "r1" / "results")
    product = PRODUCTS["motorbike_screen"]
    assert write_field(product, res, {"velocity_ms": 20.0})
    with np.load(res / "field.npz") as f:
        assert len(f["cp"]) == 4 and "patches" in f
    assert not field_averaged(res / "field.npz")
    avg = _vtk_case(tmp_path / "runs" / "r3" / "results", mean=True)
    assert write_field(product, avg, {"velocity_ms": 20.0, "iterations": 500, "average_iterations": 100})
    assert field_averaged(avg / "field.npz")
    with np.load(avg / "field.npz") as f:
        assert int(f["average_iterations"]) == 100
    assert PRODUCTS["crashbox"].field is None
    assert not write_field(product, tmp_path, {})  # no VTK: nothing written

    # the CLI fills in runs that lack it
    from simkivo_api import cli
    from simkivo_api.db import Database, Run
    (res / "field.npz").unlink()
    db = Database(f"sqlite:///{tmp_path / 'simkivo.db'}")
    with db.session() as s:
        s.add(Run(id="r1", owner_id="u", label="x", product="motorbike_screen", params={},
                  options={"velocity_ms": 20.0}, cluster="dev", ntasks=1, state="COMPLETED"))
        s.add(Run(id="r2", owner_id="u", label="y", product="crashbox", params={}, options={},
                  cluster="dev", ntasks=1, state="COMPLETED"))
        s.commit()
    monkeypatch.setenv("SIMKIVO_DATA", str(tmp_path))
    assert cli.fields_command(["backfill"]) == 0
    assert (res / "field.npz").exists()
