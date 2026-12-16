import json
import math

import pytest
from simkivo_model.cli import main
from simkivo_model.openfoam_case import ExternalAeroSetup, write_case
from simkivo_model.products.ahmed import AhmedParams, export_obj, solid


def test_slant_removes_expected_volume():
    base = solid(AhmedParams(slant_angle=0)).val().Volume()
    for ang in (25, 35):
        a = math.radians(ang)
        wedge = 0.5 * 222 * math.cos(a) * 222 * math.sin(a) * 389
        v = solid(AhmedParams(slant_angle=ang)).val().Volume()
        assert base - v == pytest.approx(wedge, rel=1e-3)


def test_obj_in_metres_and_closed(tmp_path):
    info = export_obj(AhmedParams(), tmp_path / "b.obj")
    (lo, hi) = info["bbox_m"]
    assert hi[0] - lo[0] == pytest.approx(1.044, abs=1e-3)
    assert lo[2] == pytest.approx(0.05, abs=1e-3)
    text = (tmp_path / "b.obj").read_text()
    assert text.count("\nf ") == info["triangles"] and "g motorBike" in text


def test_case_env(tmp_path):
    (tmp_path / "b.obj").write_text("v 0 0 0\n")
    write_case(tmp_path / "case", tmp_path / "b.obj", ExternalAeroSetup(aref=0.112, lref=1.044))
    env = (tmp_path / "case" / "case.env").read_text()
    assert "AERO_U=40" in env and "AERO_LEVELS='(6 7)'" in env
    assert (tmp_path / "case" / "constant" / "triSurface" / "motorBike.obj").exists()
    assert "AERO_AVG_ITERS" not in env  # no averaging unless asked
    write_case(tmp_path / "avg", tmp_path / "b.obj",
               ExternalAeroSetup(aref=0.112, lref=1.044, iterations=500, average_iterations=200))
    assert "AERO_AVG_ITERS=200" in (tmp_path / "avg" / "case.env").read_text()


def test_cli_schema_and_validation(capsys):
    main(["schema", "crashbox"])
    schema = json.loads(capsys.readouterr().out)
    assert "thickness" in schema["properties"]
    with pytest.raises(SystemExit, match="too deep"):
        main(["crashbox", "-o", "/tmp/x", "--params", '{"beads": [{"z": 50, "depth": 30}]}'])
