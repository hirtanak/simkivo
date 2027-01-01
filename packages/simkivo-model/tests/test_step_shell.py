# SPDX-License-Identifier: MIT
# Copyright (c) 2026 hirtanak
# Derived from the MeshNavo integration geometry and rejection tests (originally MIT OR Apache-2.0).
# MIT is selected for this file; see packages/simkivo-model/LICENSES/MeshNavo-MIT.txt
# and docs/compliance/meshnavo-integration.md.
"""The MeshNavo mesher of the crash box (the default; CI sets SIMKIVO_REQUIRE_MESHNAVO so it always runs)."""

import json
import os
from collections import Counter
from unittest.mock import patch

import numpy as np
import pytest
from simkivo_model import meshers
from simkivo_model.products.crashbox import Bead, CrashBoxParams, export, midsurface
from simkivo_model.shell_mesh import ShellMesh

GMSH = meshers.problem("gmsh") is None  # the GPL package simkivo-gmsh: installed only on request
if GMSH:
    meshers.load_mesher("gmsh")  # before CadQuery (see simkivo_model.meshers)

if os.environ.get("SIMKIVO_REQUIRE_MESHNAVO"):
    import meshnavo
else:
    meshnavo = pytest.importorskip("meshnavo", reason="installed by uv sync")

from simkivo_model import step_shell
from simkivo_model.step_shell import _check_edge_incidence, read_step_shell

PLAIN = CrashBoxParams()
BEADED = CrashBoxParams(beads=[Bead(z=120), Bead(z=170, faces="y")])


def step(shape, path):
    import cadquery as cq

    cq.exporters.export(cq.Workplane().add(shape), str(path))
    return path


def edge_uses(mesh) -> Counter:
    return Counter(tuple(sorted((int(a), int(b)))) for cells in (mesh.quads, mesh.triangles)
                   for el in cells for a, b in zip(el, np.roll(el, -1)))


@pytest.fixture
def halving(monkeypatch):
    """The way for shells with other than four-sided faces, also for the tubes."""
    monkeypatch.setattr(step_shell, "_edge_divisions", lambda faces, size: None)


@pytest.mark.parametrize("params", [PLAIN, BEADED, CrashBoxParams(beads=[Bead(z=60, faces="xy")])])
@pytest.mark.parametrize("size", [5.0, 10.0, 15.0])
def test_each_edge_is_divided_by_its_length(tmp_path, params, size):
    path = tmp_path / "m.step"
    export(params, str(path))
    s = read_step_shell(path, size)
    assert (s.method, s.levels, len(s.triangles)) == ("edges", None, 0)
    q = ShellMesh(s.nodes, s.quads, s.triangles).quality()
    assert q["edge_mean"] == pytest.approx(size, rel=0.15)
    if not GMSH:
        return
    gmsh = meshers.mesh_step_shell(path, size, "gmsh")[0]
    assert q["edge_min"] > 0.8 * gmsh.quality()["edge_min"]  # the time step of the solver follows it
    assert q["elements"] == pytest.approx(gmsh.n_elements, rel=0.25)
    uses = edge_uses(s)
    assert set(uses.values()) == {1, 2}
    free = {n for e, k in uses.items() if k == 1 for n in e}
    assert set(np.round(s.nodes[np.array(sorted(free)) - 1, 2], 6)) == {0.0, 200.0}
    assert len(np.unique(np.round(s.nodes, 6), axis=0)) == len(s.nodes)


def test_without_recombination_the_grid_has_triangles(tmp_path):
    path = step(midsurface(BEADED), tmp_path / "m.step")
    quads, tris = read_step_shell(path, 10.0), read_step_shell(path, 10.0, recombine=False)
    assert (len(tris.quads), len(tris.triangles)) == (0, 2 * len(quads.quads))
    assert tris.area_mm2 == pytest.approx(quads.area_mm2)


def test_other_faces_are_halved(tmp_path):
    import cadquery as cq

    base, top = [(0, 0, 0), (40, 0, 0), (40, 40, 0), (0, 40, 0)], (20, 20, 30)
    faces = [cq.Face.makeFromWires(cq.Wire.makePolygon([a, b, top], close=True))
             for a, b in zip(base, base[1:] + base[:1])]
    s = read_step_shell(step(cq.Shell.makeShell(faces), tmp_path / "p.step"), 5.0)
    assert s.method == "halving" and (s.faces, s.shared_edges, s.boundary_segments) == (4, 4, 4 << s.levels)


@pytest.mark.parametrize("params", [PLAIN, BEADED])
@pytest.mark.parametrize("size", [5.0, 10.0, 15.0])
def test_mean_edge_is_the_closest_to_the_element_size(tmp_path, params, size, halving):
    path = tmp_path / "m.step"
    export(params, str(path))
    s = read_step_shell(path, size)
    mean = ShellMesh(s.nodes, s.quads, s.triangles).quality()["edge_mean"]
    # one step finer or coarser halves or doubles every edge: neither is closer
    assert abs(mean - size) <= abs(mean / 2 - size) + 0.1 and abs(mean - size) <= abs(mean * 2 - size) + 0.1
    # faces are stitched together: only the two open ends are free edges, and no node is double
    uses = edge_uses(s)
    assert set(uses.values()) == {1, 2}
    free = {n for e, k in uses.items() if k == 1 for n in e}
    assert set(np.round(s.nodes[np.array(sorted(free)) - 1, 2], 6)) == {0.0, 200.0}
    assert len(np.unique(np.round(s.nodes, 6), axis=0)) == len(s.nodes)
    if not GMSH:
        return
    gmsh_elements = meshers.mesh_step_shell(path, size, "gmsh")[0].n_elements
    assert gmsh_elements / 4 < len(s.quads) + len(s.triangles) < gmsh_elements * 4


def test_plain_tube_and_a_rotated_one(tmp_path):
    s = read_step_shell(step(midsurface(PLAIN), tmp_path / "a.step"), 8.0)
    assert (len(s.nodes), len(s.quads), len(s.triangles)) == (832, 800, 0)  # 4 faces of 8 x 25
    assert (s.faces, s.shared_edges, s.boundary_segments) == (4, 4, 64)
    assert s.area_mm2 == pytest.approx(48000)
    turned = midsurface(PLAIN).rotate((0, 0, 0), (1, 1, 0), 33).translate((50, -99, 12))
    r = read_step_shell(step(turned, tmp_path / "b.step"), 8.0)
    assert (len(r.nodes), len(r.quads), r.shared_edges) == (832, 800, 4)
    assert r.area_mm2 == pytest.approx(48000)


def test_millimetres_whatever_the_unit_of_the_file(tmp_path):
    mm = step(midsurface(PLAIN), tmp_path / "mm.step")
    text, unit = mm.read_text(), "SI_UNIT(.MILLI.,.METRE.)"
    assert unit in text
    cm = tmp_path / "cm.step"
    cm.write_text(text.replace(unit, "SI_UNIT(.CENTI.,.METRE.)"))
    a, b = read_step_shell(mm, 15.0), read_step_shell(cm, 150.0)
    np.testing.assert_allclose(b.nodes, a.nodes * 10, rtol=1e-12, atol=1e-12)
    np.testing.assert_array_equal(b.quads, a.quads)


def test_too_many_elements_are_refused(tmp_path, monkeypatch):
    path = step(midsurface(BEADED), tmp_path / "m.step")
    with pytest.raises(ValueError, match="element size 0.3 mm exceeds the element limit.*larger elements"):
        read_step_shell(path, 0.3)
    with monkeypatch.context() as m, pytest.raises(ValueError, match="exceeds the element limit"):
        m.setattr(step_shell, "_edge_divisions", lambda faces, size: None)
        read_step_shell(path, 0.3)
    for bad in (0, -1, float("nan")):
        with pytest.raises(ValueError, match="finite and positive"):
            read_step_shell(path, bad)


def test_the_last_depth_within_the_limit_is_used_while_it_is_the_closest(tmp_path, halving):
    path = step(midsurface(PLAIN), tmp_path / "m.step")
    # depth 7 (131,072 triangles) has a mean edge of 1.016 mm, depth 8 (524,288) would have 0.508 mm
    with patch.object(step_shell, "_face_mesh", wraps=step_shell._face_mesh) as meshed:
        s = read_step_shell(path, 0.9)
    assert (s.levels, len(s.quads), len(s.triangles)) == (7, 65536, 0)
    assert max(call.args[1] for call in meshed.call_args_list) == 7  # the refused depth is not meshed
    with pytest.raises(ValueError, match="exceeds the element limit"):
        read_step_shell(path, 0.7)  # depth 8 would be closer


def test_unsupported_geometry_is_refused(tmp_path):
    import cadquery as cq

    tube = cq.Solid.makeCylinder(10, 20)
    curved = next(f for f in tube.Faces() if f.geomType() == "CYLINDER")
    with pytest.raises(ValueError, match="curved surfaces|incomplete or repeated wire|one topological shell"):
        read_step_shell(step(cq.Shell.makeShell([curved]), tmp_path / "c.step"), 5.0)

    def wire(points):
        return cq.Wire.makePolygon(points, close=True)

    front = wire([(0, 0, 0), (20, 0, 0), (20, 20, 0), (0, 20, 0)])
    hole = wire([(5, 5, 0), (5, 15, 0), (15, 15, 0), (15, 5, 0)])
    side = wire([(20, 0, 0), (20, 0, 20), (20, 20, 20), (20, 20, 0)])
    shell = cq.Shell.makeShell([cq.Face.makeFromWires(front, [hole]), cq.Face.makeFromWires(side)])
    with pytest.raises(ValueError, match="holes are unsupported"):
        read_step_shell(step(shell, tmp_path / "h.step"), 10.0)


@pytest.mark.parametrize("flip, message", [(True, "invalid element orientation"),
                                           (False, "crack or an over-connected edge")])
def test_a_broken_mesh_is_not_accepted(tmp_path, flip, message):
    path = step(midsurface(PLAIN), tmp_path / "m.step")
    polygon = meshnavo.polygon

    def corrupt(*args, **kw):
        m = polygon(*args, **kw)
        if flip:
            m.quads[0] = m.quads[0, ::-1].copy()
        elif len(m.quads) > 1:
            m.quads[1] = m.quads[0]
        return m

    with patch.object(step_shell.meshnavo, "polygon", corrupt), pytest.raises(ValueError, match=message):
        read_step_shell(path, 25.0)


def test_edge_check_with_narrow_and_wide_keys():
    none = np.empty((0, 4), dtype=np.int64)
    for n in (92681, 92682):  # both sides of the 32-bit limit of the packed edge keys
        a, b, c, d = range(n - 3, n + 1)
        cells = np.array([[a, b, c], [a, c, d]], dtype=np.int64)
        rim = np.array([a, b, c, d, a], dtype=np.int64)
        assert _check_edge_incidence(cells, none, [rim], n) == 4
        with pytest.raises(ValueError, match="crack"):
            _check_edge_incidence(cells, none, [rim[:-1]], n)
        with pytest.raises(ValueError, match="over-connected"):
            _check_edge_incidence(np.repeat(cells[:1], 3, axis=0), none, [], n)


def test_crashbox_case_with_meshnavo(tmp_path, capsys):
    from simkivo_model.cli import main

    main(["crashbox", "-o", str(tmp_path), "--size", "15", "--mesher", "meshnavo"])
    info = json.loads(capsys.readouterr().out)
    assert info["mesher"] == "meshnavo" and info["mesher_versions"] == meshers.mesher_versions("meshnavo")
    assert info["mesh"]["quad_ratio"] == 1 and info["step_shell"]["shared_edges"] == 4
    assert (tmp_path / "CRASHBOX_0000.rad").is_file()
