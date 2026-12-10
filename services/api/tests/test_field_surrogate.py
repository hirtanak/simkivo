import numpy as np
import pytest
from simkivo_api import field_surrogate as fs


def plate(length=0.3, rake=30.0, width=0.3, n=20, cp_of=lambda u, v, side: 0.0):
    """A screen-like plate in the x-z plane (front, back and rim faces) plus a little body."""
    a = np.radians(rake)
    axis = np.array([np.cos(a), 0.0, np.sin(a)])  # along the plate, upwards
    pn = np.array([np.sin(a), 0.0, -np.cos(a)])  # +x side: the front's normal (into the solid)
    rows = []
    for side, sign in ((0, 1.0), (1, -1.0)):
        for u in np.linspace(0.02, 0.98, n):
            for v in np.linspace(-0.95, 0.95, n):
                c = u * length * axis + np.array([0, v * width / 2, 0]) - sign * 0.005 * pn
                rows.append((c, sign * pn, cp_of(u, v, side), 1, 1e-4))
    for u in np.linspace(0.02, 0.98, n):  # rim along both long edges
        for v in (-1.0, 1.0):
            rows.append((u * length * axis + np.array([0, v * width / 2, 0]), np.array([0, v, 0]),
                         cp_of(u, v, 2), 1, 1e-5))
    for i in range(50):  # body faces, including a thin part's two sides
        c = np.array([1.0 + 0.01 * i, 0.0, 0.5])
        rows.append((c, np.array([1.0, 0, 0]), 0.5, 4, 1e-3))
        rows.append((c + [0, 0, 1e-4], np.array([-1.0, 0, 0]), -0.5, 4, 1e-3))
    rows.append((np.array([0.0, 0, 0]), np.array([0, 0, -1.0]), 0.0, 0, 1.0))  # ground
    c, nrm, cp, g, a_ = map(np.array, zip(*rows, strict=True))
    return {"center": c, "normal": nrm, "cp": cp.astype(float), "group": g.astype(np.uint8), "area": a_,
            "groups": np.array(["ground", "screen", "helmet", "rider", "bike"])}


def test_screen_coordinates_separate_sides_and_span_the_plate():
    f = plate()
    s = f["group"] == 1
    uvs = fs.screen_coords(f["center"][s], f["normal"][s])
    assert uvs[:, 0].min() == pytest.approx(0) and uvs[:, 0].max() == pytest.approx(1)
    assert np.abs(uvs[:, 1]).max() == pytest.approx(1, abs=0.06)
    sides = uvs[:, 2]
    assert (sides[:400] == 0).all() and (sides[400:800] == 1).all() and (sides[800:] == 2).all()


def test_layout_round_trip_and_thin_parts_keep_their_side():
    f = plate(cp_of=lambda u, v, side: u + 0.1 * v + side)
    lay = fs.Layout.from_field(f, nu=40, nv=40)
    back = lay.decode(lay.encode(f), f)
    body = f["group"] == 4
    assert np.allclose(back[body], f["cp"][body])  # +0.5 / -0.5 sides not mixed up
    s = f["group"] == 1
    assert np.abs(back[s] - f["cp"][s]).max() < 0.05
    assert np.isnan(back[f["group"] == 0]).all()
    # another design with a different screen maps onto the same layout size
    g = plate(length=0.2, rake=50, width=0.4, n=12, cp_of=lambda u, v, side: u)
    assert lay.encode(g).shape == (lay.size,) and len(lay.weight) == lay.size


def test_pressure_drag_and_errors():
    f = plate()
    body = f["group"] == 4
    # thin plate: +0.5 on the front (normal +x) and -0.5 on the back (-x): (0.5 + 0.5) * area
    assert fs.pressure_drag(f["cp"][body], f["normal"][body], f["area"][body], aref=1.0) == pytest.approx(0.05)
    e = fs.field_errors(f["cp"].copy(), f, [str(n) for n in f["groups"]])
    assert e["all"] == 0 and e["cd_pred"] == e["cd_true"]
    e = fs.field_errors(f["cp"] * 1.1, f, [str(n) for n in f["groups"]])
    assert e["bike"] == pytest.approx(0.1)


def test_pod_gp_learns_a_field_from_parameters():
    rng = np.random.default_rng(0)
    x = rng.random((30, 2))
    basis = rng.normal(size=(3, 200))
    y = (np.c_[x[:, 0], x[:, 1] ** 2, np.sin(3 * x[:, 0])] @ basis) + 1.0
    m = fs.PodGp(energy=0.9999).fit(x[:25], y[:25], weight=np.ones(200))
    assert m.k <= 24 and m.captured > 0.999
    pred = m.predict(x[25:])
    assert np.linalg.norm(pred - y[25:]) / np.linalg.norm(y[25:]) < 0.02
